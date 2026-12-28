import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api/client";
import ConfirmDialog from "../components/ConfirmDialog";
import DiscDeleteDialog from "../components/DiscDeleteDialog";

const SEARCH_DEBOUNCE_MS = 300;
const POLL_INTERVAL_MS = 3000;

function fmtBytesShort(b) {
  if (b >= 1e9) return `${(b / 1e9).toFixed(1)} GB`;
  if (b >= 1e6) return `${(b / 1e6).toFixed(1)} MB`;
  if (b >= 1e3) return `${(b / 1e3).toFixed(1)} KB`;
  return `${b} B`;
}

function formatDate(isoStr) {
  if (!isoStr) return null;
  const d = new Date(isoStr);
  return d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
}

function QualityBadge({ row }) {
  if (!row.disc_id) return <span className="catalogue-dim">—</span>;

  const { disc_status: status, disc_rip_method: method, disc_rip_quality: quality,
          disc_rip_reason: reason, disc_imported: imported,
          disc_unreadable_bytes: unreadableBytesRaw,
          disc_main_title_unreadable_bytes: mainTitleUnreadableRaw } = row;

  const unreadableBytes = unreadableBytesRaw != null && unreadableBytesRaw > 0 ? unreadableBytesRaw : null;
  const lostSuffix = unreadableBytes ? ` · ${fmtBytesShort(unreadableBytes)} lost` : "";
  // Main-title annotation suffix: only shown when there are lost bytes and analysis ran
  const mainTitleSuffix = unreadableBytes && mainTitleUnreadableRaw != null
    ? (mainTitleUnreadableRaw > 0
        ? ` · ${fmtBytesShort(mainTitleUnreadableRaw)} in main title`
        : " · main title intact")
    : "";
  // Modifier class for dirty/rescued pills based on main-title impact
  const mtClass = mainTitleUnreadableRaw == null
    ? ""
    : mainTitleUnreadableRaw === 0 ? " mt-intact" : " mt-affected";

  if (imported) {
    return <span className="quality-badge legacy">◇ Legacy</span>;
  }

  // In-progress: check status first so method/quality can't produce a stale Clean badge
  if (status === "queued" || status === "ripping" || status === "building") {
    const reRipLabel = (status === "ripping" || status === "building") ? "re-ripping" : "re-rip queued";
    if (!quality) {
      return <span className="quality-badge pending">◌ Pending</span>;
    }
    // Has an existing rip result — show it with re-rip suffix
    if (method === "makemkv") {
      const isClean = quality !== "dirty";
      const tooltipReason =
        reason === "protected"        ? "disc was copy-protected; re-ripped with MakeMKV" :
        reason === "dirty"            ? "dvdbackup reported a dirty rip; re-ripped with MakeMKV" :
        reason === "dvdbackup_failed" ? "dvdbackup failed; re-ripped with MakeMKV" :
        "ripped with MakeMKV";
      return (
        <span className={`quality-badge ${isClean ? "clean" : `dirty${mtClass}`}`} title={tooltipReason}>
          {isClean ? `✓ Clean · MakeMKV · ${reRipLabel}` : `⚠ Dirty · MakeMKV · ${reRipLabel}`}
        </span>
      );
    }
    if (quality === "dirty") return <span className={`quality-badge dirty${mtClass}`}>⚠ Dirty · {method || "dvdbackup"} · {reRipLabel}{lostSuffix}{mainTitleSuffix}</span>;
    if (quality === "clean") return <span className="quality-badge clean">✓ Clean · {method || "dvdbackup"} · {reRipLabel}</span>;
    return <span className="quality-badge pending">◌ Pending</span>;
  }

  if (status === "cancelled") {
    return <span className="quality-badge not-ripped">– Not ripped</span>;
  }
  if (status === "error") {
    return <span className="quality-badge failed">✗ Failed</span>;
  }
  if (status === "protected") {
    return <span className="status-pill protected">Protected</span>;
  }
  if (method === "makemkv") {
    const isClean = quality !== "dirty";
    const tooltipReason =
      reason === "protected"        ? "disc was copy-protected; re-ripped with MakeMKV" :
      reason === "dirty"            ? "dvdbackup reported a dirty rip; re-ripped with MakeMKV" :
      reason === "dvdbackup_failed" ? "dvdbackup failed; re-ripped with MakeMKV" :
      "ripped with MakeMKV";
    return (
      <span className={`quality-badge ${isClean ? "clean" : `dirty${mtClass}`}`} title={tooltipReason}>
        {isClean ? "✓ Clean · MakeMKV" : "⚠ Dirty · MakeMKV"}
      </span>
    );
  }
  if (quality === "rescued") {
    return (
      <span className={`quality-badge rescued${mtClass}`}>
        ✦ Rescued · ddrescue{lostSuffix}{mainTitleSuffix}
      </span>
    );
  }
  if (quality === "dirty") {
    return <span className={`quality-badge dirty${mtClass}`}>⚠ Dirty · {method || "dvdbackup"}{lostSuffix}{mainTitleSuffix}</span>;
  }
  if (quality === "clean") {
    return <span className="quality-badge clean">✓ Clean · {method || "dvdbackup"}</span>;
  }
  return <span className="catalogue-dim">—</span>;
}

function RowTypeBadge({ type, discStatus, discRipQuality, discImported }) {
  if (type === "matched")      return <span className="status-pill good">Matched</span>;
  if (type === "unripped")     return <span className="status-pill running">Unripped</span>;
  if (type === "unmatched_rip") {
    // Rip currently in flight → always "In progress", regardless of prior history
    if (discStatus === "queued" || discStatus === "ripping" || discStatus === "building") {
      return <span className="status-pill in-progress">In progress</span>;
    }
    // Terminal state: cancelled/error with no usable rip result
    const hasRip = discRipQuality || discImported;
    if (!hasRip) return <span className="status-pill no-rip">No Rip</span>;
    // Completed disc with a rip result but no catalog match
    return <span className="status-pill imperfect">Unmatched Rip</span>;
  }
  return null;
}

function RescueCell({ row }) {
  const { disc_rip_method: method, disc_rescue_run_summary: rrs } = row;

  if (method === "ddrescue") {
    return <span className="catalogue-dim">Installed</span>;
  }

  if (!rrs) {
    return <span className="catalogue-dim">—</span>;
  }

  const isRunning = rrs.is_running;
  const unreadable = rrs.unreadable_bytes;
  const mainTitleUnreadable = rrs.main_title_unreadable_bytes;

  if (unreadable == null) {
    return <span className="catalogue-dim">{isRunning ? "Running · " : ""}—</span>;
  }

  if (unreadable === 0) {
    return <span>{isRunning ? "Running · " : ""}Fully recovered</span>;
  }

  return (
    <span>
      {isRunning ? "Running · " : ""}
      {fmtBytesShort(unreadable)} unread
      {mainTitleUnreadable != null ? (
        mainTitleUnreadable > 0
          ? <span style={{ color: "var(--error)" }}> · {fmtBytesShort(mainTitleUnreadable)} in main title</span>
          : <span style={{ color: "var(--good)" }}> · main title intact</span>
      ) : isRunning ? (
        <span style={{ color: "var(--text)" }}> · main title: pending</span>
      ) : null}
    </span>
  );
}

export default function DvdCatalogue() {
  const [syncStatus, setSyncStatus] = useState(null);
  const [triggering, setTriggering] = useState(false);
  const pollRef = useRef(null);

  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(null);
  const [group1, setGroup1] = useState(null);    // null | "ripped" | "unripped" | "matched" | "unmatched"
  const [idStatus, setIdStatus] = useState(null); // null | "identified" | "unidentified"
  const [quality, setQuality] = useState(null);   // null | "clean" | "dirty" | "failed" | "legacy"
  const [mtStatus, setMtStatus] = useState(null); // null | "intact" | "damaged"
  const [search, setSearch] = useState("");
  const [sort, setSort] = useState("collection");

  const fetchRows = useCallback((g1, is, q, mt, s, so) => {
    const rp = ["ripped", "unripped"].includes(g1) ? g1 : null;
    const mp = ["matched", "unmatched"].includes(g1) ? g1 : null;
    api.getDvdCatalogue({ ripStatus: rp, idStatus: is, mmStatus: mp, quality: q, mtStatus: mt, search: s, sort: so })
      .then((data) => { setRows(data); setLoadError(null); })
      .catch((e) => setLoadError(e.message))
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => {
    const handle = setTimeout(() => fetchRows(group1, idStatus, quality, mtStatus, search, sort), SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(handle);
  }, [group1, idStatus, quality, mtStatus, search, sort, fetchRows]);

  const refreshSyncStatus = useCallback(() => {
    api.getSyncStatus().then(setSyncStatus).catch(() => {});
  }, []);

  useEffect(() => { refreshSyncStatus(); }, [refreshSyncStatus]);

  useEffect(() => {
    if (!syncStatus?.running) return;
    pollRef.current = setInterval(() => {
      api.getSyncStatus().then((data) => {
        setSyncStatus(data);
        if (!data.running) fetchRows(group1, idStatus, quality, mtStatus, search, sort);
      }).catch(() => {});
    }, POLL_INTERVAL_MS);
    return () => clearInterval(pollRef.current);
  }, [syncStatus?.running, fetchRows, group1, idStatus, quality, mtStatus, search]);

  const [deleteDiscId, setDeleteDiscId] = useState(null);
  const [clearRescueDiscId, setClearRescueDiscId] = useState(null);
  const [clearRescueErr, setClearRescueErr] = useState(null);
  const [clearingDiscIds, setClearingDiscIds] = useState(new Set());
  const clearingDiscIdsRef = useRef(new Set());

  function fmtRescueBytes(b) {
    if (b == null) return "";
    if (b >= 1e9) return ` (${(b / 1e9).toFixed(1)} GB)`;
    if (b >= 1e6) return ` (${(b / 1e6).toFixed(0)} MB)`;
    return ` (${(b / 1e3).toFixed(0)} KB)`;
  }

  function handleClearRescueConfirmed() {
    const discId = clearRescueDiscId;
    setClearRescueDiscId(null);
    setClearRescueErr(null);
    // Mark clearing immediately so the row updates before the API round-trip.
    const withId = new Set(clearingDiscIdsRef.current);
    withId.add(discId);
    clearingDiscIdsRef.current = withId;
    setClearingDiscIds(withId);
    api.rescueClearForDisc(discId)
      .catch((e) => {
        setClearRescueErr(e.message);
        const without = new Set(clearingDiscIdsRef.current);
        without.delete(discId);
        clearingDiscIdsRef.current = without;
        setClearingDiscIds(without);
      });
  }

  // Poll the catalogue while any clears are in-flight.
  useEffect(() => {
    if (clearingDiscIds.size === 0) return;
    const id = setInterval(() => {
      fetchRows(group1, idStatus, quality, mtStatus, search, sort);
    }, 2000);
    return () => clearInterval(id);
  }, [clearingDiscIds.size, fetchRows, group1, idStatus, quality, mtStatus, search, sort]);

  // When rows refresh, remove discs whose rescue_files row is now gone.
  useEffect(() => {
    const clearing = clearingDiscIdsRef.current;
    if (clearing.size === 0) return;
    const done = [...clearing].filter((id) => {
      const row = rows.find((r) => r.disc_id === id);
      return row != null && row.disc_rescue_file == null;
    });
    if (done.length === 0) return;
    const next = new Set(clearing);
    done.forEach((id) => next.delete(id));
    clearingDiscIdsRef.current = next;
    setClearingDiscIds(next);
  }, [rows]);

  async function handleSyncNow() {
    setTriggering(true);
    try {
      const data = await api.triggerSync();
      if (data.status === "started") {
        setSyncStatus((s) => ({ ...(s || {}), running: true, progress: null }));
      }
      refreshSyncStatus();
    } finally {
      setTriggering(false);
    }
  }

  const syncing = Boolean(syncStatus?.running);
  const lastResult = syncStatus?.last_result;
  const progress = syncing ? syncStatus?.progress : null;
  const progressPct = progress ? Math.round((progress.current / progress.total) * 100) : 0;

  return (
    <div>
      <div className="panel">
        <h2>My Movies Sync</h2>
        <div className="sync-status-row">
          <span className="control-bar-label">
            Last sync:{" "}
            {syncStatus?.last_run_at
              ? new Date(syncStatus.last_run_at).toLocaleString()
              : "never"}
          </span>
          <button onClick={handleSyncNow} disabled={triggering || syncing}>
            {syncing ? "Syncing..." : "Sync Now"}
          </button>
        </div>
        {syncing && progress && (
          <div className="sync-progress-row">
            <div className="progress-bar-track">
              <div className="progress-bar-fill" style={{ width: `${progressPct}%` }} />
            </div>
            <span className="progress-bar-label">
              {progress.current} / {progress.total}
            </span>
          </div>
        )}
        {lastResult && !syncing && (
          <div className="sync-result-line">
            {lastResult.error
              ? `Last sync failed: ${lastResult.error}`
              : `Synced ${lastResult.synced} (${lastResult.inserted} new, ` +
                `${lastResult.updated} updated, ${lastResult.errors} errors) ` +
                `in ${lastResult.duration_seconds.toFixed(1)}s`}
          </div>
        )}
      </div>

      <div className="panel">
        <h2>DVD Catalogue</h2>
        <div className="catalogue-toolbar">
          <div className="catalogue-filter-groups">
            <div className="catalogue-filters">
              {[[null, "All"], ["ripped", "Ripped"], ["unripped", "Unripped"], ["matched", "Matched"], ["unmatched", "Unmatched"]].map(([key, label]) => (
                <button
                  key={key ?? "all"}
                  className={`catalogue-filter-btn${group1 === key ? " active" : ""}`}
                  onClick={() => { setGroup1(key); setLoading(true); }}
                >
                  {label}
                </button>
              ))}
            </div>
            <div className="catalogue-filters">
              {[[null, "All"], ["identified", "Identified"], ["unidentified", "Unidentified"]].map(([key, label]) => (
                <button
                  key={key ?? "all"}
                  className={`catalogue-filter-btn${idStatus === key ? " active" : ""}`}
                  onClick={() => { setIdStatus(key); setLoading(true); }}
                >
                  {label}
                </button>
              ))}
            </div>
            <div className="catalogue-filters">
              {[[null, "All"], ["clean", "Clean"], ["dirty", "Dirty"], ["rescued", "Rescued"], ["failed", "Failed"], ["legacy", "Legacy"]].map(([key, label]) => (
                <button
                  key={key ?? "all"}
                  className={`catalogue-filter-btn${quality === key ? " active" : ""}${key === "rescued" ? " rescued" : ""}`}
                  onClick={() => { setQuality(key); setLoading(true); }}
                >
                  {label}
                </button>
              ))}
            </div>
            <div className="catalogue-filters">
              {[[null, "All"], ["intact", "Main title intact"], ["damaged", "Main title damaged"]].map(([key, label]) => (
                <button
                  key={key ?? "all"}
                  className={`catalogue-filter-btn${mtStatus === key ? " active" : ""}`}
                  onClick={() => { setMtStatus(key); setLoading(true); }}
                >
                  {label}
                </button>
              ))}
            </div>
          </div>
          <div className="catalogue-filters">
            <button
              className={`catalogue-filter-btn${sort === "collection" ? " active" : ""}`}
              onClick={() => { setSort("collection"); setLoading(true); }}
              title="Sort by shelf number"
            >
              Sort: #
            </button>
            <button
              className={`catalogue-filter-btn${sort === "title" ? " active" : ""}`}
              onClick={() => { setSort("title"); setLoading(true); }}
              title="Sort by title"
            >
              Sort: A–Z
            </button>
          </div>
          <div className="catalogue-search-wrapper">
            <input
              type="text"
              className="catalog-search-input"
              placeholder="Search title, name, fingerprint…"
              value={search}
              onChange={(e) => { setSearch(e.target.value); setLoading(true); }}
            />
            {search && (
              <button
                className="catalogue-search-clear"
                onClick={() => { setSearch(""); setLoading(true); }}
                title="Clear search"
              >×</button>
            )}
          </div>
        </div>

        <div className="catalogue-count">
          {loading
            ? "Loading…"
            : `Showing ${rows.length} ${rows.length === 1 ? "entry" : "entries"}`}
        </div>

        {loadError && <div className="catalogue-empty">Error: {loadError}</div>}
{!loadError && !loading && rows.length === 0 && (
          <div className="catalogue-empty">No entries found.</div>
        )}
        {!loadError && rows.length > 0 && (
          <table className="catalogue-table">
            <thead>
              <tr>
                <th>Type</th>
                <th style={{ width: "2.5rem" }}>#</th>
                <th>My Movies</th>
                <th>DVD</th>
                <th>Ripped</th>
                <th>Quality</th>
                <th>Rescue</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row, i) => (
                <tr
                  key={`${row.row_type}-${row.catalog_id ?? "nc"}-${row.disc_id ?? i}`}
                  className="catalogue-row"
                >
                  <td><RowTypeBadge type={row.row_type} discStatus={row.disc_status} discRipQuality={row.disc_rip_quality} discImported={row.disc_imported} /></td>
                  <td className="catalogue-collection-num">
                    {row.catalog_collection_number != null
                      ? <span className="catalog-result-num">#{row.catalog_collection_number}</span>
                      : <span className="catalogue-dim">—</span>}
                  </td>
                  <td>
                    {row.catalog_title ? (
                      <>
                        <div>
                          {row.catalog_title}
                          {row.catalog_duplicate_role === "primary" && (
                            <span className="dup-badge dup-badge--primary" style={{ marginLeft: "0.4rem" }}>Primary</span>
                          )}
                          {row.catalog_duplicate_role === "secondary" && (
                            <span className="dup-badge dup-badge--secondary" style={{ marginLeft: "0.4rem" }}>Secondary</span>
                          )}
                        </div>
                        <div className="catalogue-meta">
                          {row.catalog_edition && <span style={{ marginRight: "0.4rem" }}>{row.catalog_edition}</span>}
                          {[row.catalog_year, row.catalog_imdb_id].filter(Boolean).join(" · ")}
                        </div>
                      </>
                    ) : <span className="catalogue-dim">—</span>}
                  </td>
                  <td>
                    {row.disc_id == null ? (
                      <span className="catalogue-dim">—</span>
                    ) : (
                      <>
                        <div>
                          {row.disc_temp_name || <em className="catalogue-dim">Unnamed</em>}
                        </div>
                        {row.disc_volume_label && (
                          <div className="catalogue-meta catalogue-mono">
                            {row.disc_volume_label}
                          </div>
                        )}
                      </>
                    )}
                  </td>
                  <td>
                    {row.disc_ripped_at
                      ? formatDate(row.disc_ripped_at)
                      : <span className="catalogue-dim">—</span>}
                  </td>
                  <td><QualityBadge row={row} /></td>
                  <td style={{ whiteSpace: "nowrap", fontSize: 12 }}><RescueCell row={row} /></td>
                  <td style={{ whiteSpace: "nowrap" }}>
                    {row.disc_id && row.disc_rescue_file && (
                      clearingDiscIds.has(row.disc_id) ? (
                        <span
                          className="catalogue-clearing"
                          style={{ marginRight: 4, opacity: 0.55, fontSize: 12 }}
                        >
                          clearing…
                        </span>
                      ) : (
                        <button
                          className="catalogue-delete-btn"
                          onClick={() => setClearRescueDiscId(row.disc_id)}
                          title={`Clear rescue files${fmtRescueBytes(row.disc_rescue_file.total_bytes)}`}
                          style={{ marginRight: 4 }}
                        >
                          ⌫
                        </button>
                      )
                    )}
                    {row.disc_id && (
                      <button
                        className="catalogue-delete-btn"
                        onClick={() => setDeleteDiscId(row.disc_id)}
                        title="Delete this disc record"
                      >
                        ✕
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      {deleteDiscId !== null && (
        <DiscDeleteDialog
          discId={deleteDiscId}
          onClose={() => setDeleteDiscId(null)}
          onDeleted={() => {
            setDeleteDiscId(null);
            fetchRows(group1, idStatus, quality, mtStatus, search, sort);
          }}
        />
      )}

      {clearRescueDiscId !== null && (() => {
        const row = rows.find((r) => r.disc_id === clearRescueDiscId);
        const rf = row?.disc_rescue_file;
        return (
          <ConfirmDialog
            title="Clear rescue files"
            message={`Delete rescue files for ${row?.disc_temp_name || row?.disc_volume_label || `Disc #${clearRescueDiscId}`}${fmtRescueBytes(rf?.total_bytes)}? Rescue progress will be lost.`}
            confirmLabel="Clear"
            destructive
            onConfirm={handleClearRescueConfirmed}
            onCancel={() => setClearRescueDiscId(null)}
          />
        );
      })()}

      {clearRescueErr && (
        <div style={{ position: "fixed", bottom: 16, right: 16, background: "var(--error, #c33)", color: "#fff", padding: "10px 16px", borderRadius: 6, zIndex: 2000 }}>
          {clearRescueErr}
          <button onClick={() => setClearRescueErr(null)} style={{ marginLeft: 10, cursor: "pointer", background: "none", border: "none", color: "#fff", fontWeight: 700 }}>✕</button>
        </div>
      )}
    </div>
  );
}
