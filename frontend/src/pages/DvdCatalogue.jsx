import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api/client";
import DiscDeleteDialog from "../components/DiscDeleteDialog";

const SEARCH_DEBOUNCE_MS = 300;
const POLL_INTERVAL_MS = 3000;

function formatDate(isoStr) {
  if (!isoStr) return null;
  const d = new Date(isoStr);
  return d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
}

function QualityBadge({ row }) {
  if (!row.disc_id) return <span className="catalogue-dim">—</span>;

  const { disc_status: status, disc_rip_method: method, disc_rip_quality: quality,
          disc_rip_reason: reason, disc_imported: imported } = row;

  if (imported) {
    return <span className="quality-badge legacy">◇ Legacy</span>;
  }
  if (status === "error") {
    return <span className="quality-badge failed">✗ Failed</span>;
  }
  if (status === "cancelled") {
    return <span className="quality-badge not-ripped">– Not ripped</span>;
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
      <span className={`quality-badge ${isClean ? "clean" : "dirty"}`} title={tooltipReason}>
        {isClean ? "✓ Clean · MakeMKV" : "⚠ Dirty · MakeMKV"}
      </span>
    );
  }
  if (quality === "dirty") {
    return <span className="quality-badge dirty">⚠ Dirty · dvdbackup</span>;
  }
  if (quality === "clean") {
    return <span className="quality-badge clean">✓ Clean · dvdbackup</span>;
  }
  return <span className="catalogue-dim">—</span>;
}

function RowTypeBadge({ type, discStatus }) {
  if (type === "matched")      return <span className="status-pill good">Matched</span>;
  if (type === "unripped")     return <span className="status-pill running">Unripped</span>;
  if (type === "unmatched_rip") {
    const noRip = discStatus === "cancelled" || discStatus === "error";
    return noRip
      ? <span className="status-pill">No Rip</span>
      : <span className="status-pill imperfect">Unmatched Rip</span>;
  }
  return null;
}

export default function DvdCatalogue() {
  const [syncStatus, setSyncStatus] = useState(null);
  const [triggering, setTriggering] = useState(false);
  const pollRef = useRef(null);

  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(null);
  const [ripStatus, setRipStatus] = useState(null);   // null | "ripped" | "unripped"
  const [idStatus, setIdStatus] = useState(null);     // null | "identified" | "unidentified"
  const [mmStatus, setMmStatus] = useState(null);     // null | "matched" | "unmatched"
  const [quality, setQuality] = useState(null);       // null | "clean_dvdbackup" | "clean_makemkv" | "dirty" | "failed" | "not_ripped" | "legacy"
  const [search, setSearch] = useState("");
  const [sort, setSort] = useState("collection");

  const fetchRows = useCallback((rs, is, ms, q, s, so) => {
    api.getDvdCatalogue({ ripStatus: rs, idStatus: is, mmStatus: ms, quality: q, search: s, sort: so })
      .then((data) => { setRows(data); setLoadError(null); })
      .catch((e) => setLoadError(e.message))
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => {
    const handle = setTimeout(() => fetchRows(ripStatus, idStatus, mmStatus, quality, search, sort), SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(handle);
  }, [ripStatus, idStatus, mmStatus, quality, search, sort, fetchRows]);

  const refreshSyncStatus = useCallback(() => {
    api.getSyncStatus().then(setSyncStatus).catch(() => {});
  }, []);

  useEffect(() => { refreshSyncStatus(); }, [refreshSyncStatus]);

  useEffect(() => {
    if (!syncStatus?.running) return;
    pollRef.current = setInterval(() => {
      api.getSyncStatus().then((data) => {
        setSyncStatus(data);
        if (!data.running) fetchRows(ripStatus, idStatus, mmStatus, quality, search, sort);
      }).catch(() => {});
    }, POLL_INTERVAL_MS);
    return () => clearInterval(pollRef.current);
  }, [syncStatus?.running, fetchRows, ripStatus, idStatus, mmStatus, quality, search]);

  const [deleteDiscId, setDeleteDiscId] = useState(null);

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
            <div className="catalogue-filter-group-labeled">
              <span className="catalogue-filter-group-label">Rip:</span>
              <div className="catalogue-filters">
                {[[null, "All"], ["ripped", "Ripped"], ["unripped", "Unripped"]].map(([key, label]) => (
                  <button
                    key={key ?? "all"}
                    className={`catalogue-filter-btn${ripStatus === key ? " active" : ""}`}
                    onClick={() => { setRipStatus(key); setLoading(true); }}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>
            <div className="catalogue-filter-group-labeled">
              <span className="catalogue-filter-group-label">My Movies:</span>
              <div className="catalogue-filters">
                {[[null, "All"], ["matched", "Matched"], ["unmatched", "Unmatched"]].map(([key, label]) => (
                  <button
                    key={key ?? "all"}
                    className={`catalogue-filter-btn${mmStatus === key ? " active" : ""}`}
                    onClick={() => { setMmStatus(key); setLoading(true); }}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>
            <div className="catalogue-filter-group-labeled">
              <span className="catalogue-filter-group-label">Identification:</span>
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
            </div>
            <div className="catalogue-filter-group-labeled">
              <span className="catalogue-filter-group-label">Quality:</span>
              <div className="catalogue-filters">
                {[
                  [null, "All"],
                  ["clean_dvdbackup", "Clean · dvdbackup"],
                  ["clean_makemkv", "Clean · MakeMKV"],
                  ["dirty", "Dirty"],
                  ["failed", "Failed"],
                  ["not_ripped", "Not ripped"],
                  ["legacy", "Legacy"],
                ].map(([key, label]) => (
                  <button
                    key={key ?? "all"}
                    className={`catalogue-filter-btn${quality === key ? " active" : ""}`}
                    onClick={() => { setQuality(key); setLoading(true); }}
                  >
                    {label}
                  </button>
                ))}
              </div>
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
                <th></th>
              </tr>
            </thead>
            <tbody>
              {rows.map((row, i) => (
                <tr
                  key={`${row.row_type}-${row.catalog_id ?? "nc"}-${row.disc_id ?? i}`}
                  className="catalogue-row"
                >
                  <td><RowTypeBadge type={row.row_type} discStatus={row.disc_status} /></td>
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
                  <td>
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
            fetchRows(ripStatus, idStatus, mmStatus, dirty, search, sort);
          }}
        />
      )}
    </div>
  );
}
