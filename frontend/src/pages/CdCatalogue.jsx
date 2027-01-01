import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api/client";
import CdIdentifyPanel from "./CdIdentifyPanel.jsx";
import DiscDeleteDialog from "../components/DiscDeleteDialog";

const SEARCH_DEBOUNCE_MS = 300;

const FILTERS = [
  { key: "all", label: "All" },
  { key: "identified", label: "Identified" },
  { key: "unidentified", label: "Unidentified" },
  { key: "no_mb_match", label: "No MB Match" },
  { key: "mb_pending_error", label: "MB Issue" },
  { key: "no_artwork", label: "No artwork" },
];

const SORTS = [
  { key: "default", label: "Sort: Default" },
  { key: "album", label: "Sort: Album A–Z" },
  { key: "artist", label: "Sort: Artist A–Z" },
];


function formatDate(isoStr) {
  if (!isoStr) return null;
  const d = new Date(isoStr);
  return d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
}

function CdStatusBadge({ row }) {
  const noRip = row.disc_status === "cancelled" || row.disc_status === "error";
  if (noRip)                                   return <span className="status-pill no-rip">No Rip</span>;
  if (row.identified)                          return <span className="status-pill done">Identified</span>;
  if (row.mb_lookup_status === "not_found")    return <span className="status-pill error">No Match</span>;
  if (row.mb_lookup_status === "pending")      return <span className="status-pill running">Pending</span>;
  if (row.mb_lookup_status === "error")        return <span className="status-pill error">MB Error</span>;
  return <span className="status-pill queued">Unidentified</span>;
}

function QualityBadge({ row }) {
  if (!row.disc_id) return <span className="catalogue-dim">—</span>;
  const { disc_status: status, disc_rip_quality: quality, disc_imported: imported } = row;
  if (imported)               return <span className="quality-badge legacy">◇ Legacy</span>;
  if (status === "queued" || status === "ripping" || status === "building") {
    if (!quality) return <span className="quality-badge pending">◌ Pending</span>;
    if (quality === "dirty") return <span className="quality-badge dirty">⚠ Dirty · cdparanoia · re-ripping</span>;
    if (quality === "clean") return <span className="quality-badge clean">✓ Clean · cdparanoia · re-ripping</span>;
    return <span className="quality-badge pending">◌ Pending</span>;
  }
  if (status === "error")     return <span className="quality-badge failed">✗ Failed</span>;
  if (status === "cancelled") return <span className="quality-badge not-ripped">– Not ripped</span>;
  if (status === "protected") return <span className="status-pill protected">Protected</span>;
  if (quality === "clean")    return <span className="quality-badge clean">✓ Clean · cdparanoia</span>;
  if (quality === "dirty")    return <span className="quality-badge dirty">⚠ Dirty · cdparanoia</span>;
  return <span className="catalogue-dim">—</span>;
}

function MbCell({ row }) {
  if (row.mb_lookup_status === "found") {
    const n = row.mb_candidate_count;
    return <span>{n} candidate{n !== 1 ? "s" : ""}</span>;
  }
  if (row.mb_lookup_status === "not_found") return <span className="catalogue-dim">No match</span>;
  if (row.mb_lookup_status === "pending")   return <span className="catalogue-dim">Pending…</span>;
  if (row.mb_lookup_status === "error")     return <span className="catalogue-dim">Error</span>;
  return <span className="catalogue-dim">—</span>;
}

export default function CdCatalogue() {
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(null);
  const [deleteDiscId, setDeleteDiscId] = useState(null);
  const [filter, setFilter] = useState("all");
  const [dirty, setDirty] = useState(false);
  const [sort, setSort] = useState("default");
  const [search, setSearch] = useState("");
  const [reidentifyDisc, setReidentifyDisc] = useState(null);
  const [reidentifyLoadingId, setReidentifyLoadingId] = useState(null);
  const [retryLookupLoadingId, setRetryLookupLoadingId] = useState(null);
  const [retryLookupError, setRetryLookupError] = useState(null);
  const [artworkFetchingIds, setArtworkFetchingIds] = useState(new Set());
  const artworkFetchTimers = useRef(new Map());

  const fetchRows = useCallback((f, d, s, so) => {
    api.getCdCatalogue(f, s, d, so)
      .then((data) => { setRows(data); setLoadError(null); })
      .catch((e) => setLoadError(e.message))
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => {
    const handle = setTimeout(() => fetchRows(filter, dirty, search, sort), SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(handle);
  }, [filter, dirty, search, sort, fetchRows]);

  async function handleRetryLookup(discId) {
    setRetryLookupLoadingId(discId);
    setRetryLookupError(null);
    try {
      await api.retryLookup(discId);
      fetchRows(filter, dirty, search, sort);
    } catch (e) {
      setRetryLookupError(e.message);
    } finally {
      setRetryLookupLoadingId(null);
    }
  }

  async function handleReidentify(discId) {
    setReidentifyLoadingId(discId);
    try {
      const disc = await api.disc(discId);
      setReidentifyDisc(disc);
    } finally {
      setReidentifyLoadingId(null);
    }
  }

  function startArtworkPoll(discId) {
    setArtworkFetchingIds((prev) => { const s = new Set(prev); s.add(discId); return s; });
    if (artworkFetchTimers.current.has(discId)) {
      clearTimeout(artworkFetchTimers.current.get(discId));
    }
    artworkFetchTimers.current.set(discId, setTimeout(() => {
      setArtworkFetchingIds((prev) => { const s = new Set(prev); s.delete(discId); return s; });
      artworkFetchTimers.current.delete(discId);
    }, 60000));
  }

  useEffect(() => {
    if (artworkFetchingIds.size === 0) return;
    const timer = setInterval(async () => {
      for (const discId of artworkFetchingIds) {
        try {
          const r = await fetch(`/api/discs/${discId}/cover`);
          if (r.ok) {
            clearTimeout(artworkFetchTimers.current.get(discId));
            artworkFetchTimers.current.delete(discId);
            setArtworkFetchingIds((prev) => { const s = new Set(prev); s.delete(discId); return s; });
            fetchRows(filter, dirty, search, sort);
          }
        } catch (_) { /* ignore transient errors */ }
      }
    }, 2000);
    return () => clearInterval(timer);
  }, [artworkFetchingIds, fetchRows, filter, dirty, search, sort]);

  return (
    <div>
      <div className="panel">
        <h2>CD Catalogue</h2>
        <div className="catalogue-toolbar">
          <div className="catalogue-filter-groups">
            <div className="catalogue-filters">
              {FILTERS.map((f) => (
                <button
                  key={f.key}
                  className={`catalogue-filter-btn${filter === f.key ? " active" : ""}`}
                  onClick={() => { setFilter(f.key); setLoading(true); }}
                >
                  {f.label}
                </button>
              ))}
            </div>
            <div className="catalogue-filters">
              <button
                className={`catalogue-filter-btn catalogue-filter-btn--warn${dirty ? " active" : ""}`}
                onClick={() => { setDirty((v) => !v); setLoading(true); }}
              >
                Dirty
              </button>
            </div>
          </div>
          <div className="catalogue-filters">
            {SORTS.map((s) => (
              <button
                key={s.key}
                className={`catalogue-filter-btn${sort === s.key ? " active" : ""}`}
                onClick={() => { setSort(s.key); setLoading(true); }}
              >
                {s.label}
              </button>
            ))}
          </div>
          <div className="catalogue-search-wrapper">
            <input
              type="text"
              className="catalog-search-input"
              placeholder="Search album, artist, fingerprint…"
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
            : `Showing ${rows.length} ${rows.length === 1 ? "disc" : "discs"}`}
        </div>

        {loadError && <div className="catalogue-empty">Error: {loadError}</div>}
{retryLookupError && <div className="catalogue-empty" style={{ color: "var(--error)" }}>Retry lookup failed: {retryLookupError}</div>}
        {!loadError && !loading && rows.length === 0 && (
          <div className="catalogue-empty">No discs found.</div>
        )}
        {!loadError && rows.length > 0 && (
          <table className="catalogue-table">
            <thead>
              <tr>
                <th>Status</th>
                <th>Album</th>
                <th>Artist</th>
                <th>Tracks</th>
                <th>MusicBrainz</th>
                <th>Ripped</th>
                <th>Quality</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => {
                const tracksMissing = row.track_count > 0 && row.titled_tracks < row.track_count;
                return (
                  <tr key={row.disc_id} className="catalogue-row">
                    <td>
                      <CdStatusBadge row={row} />
                      {row.identified && artworkFetchingIds.has(row.disc_id) && (
                        <span className="cd-no-artwork-badge cd-artwork-fetching-badge">Fetching artwork…</span>
                      )}
                      {row.identified && !row.has_cover && !artworkFetchingIds.has(row.disc_id) && (
                        <span className="cd-no-artwork-badge">No artwork</span>
                      )}
                    </td>
                    <td>
                      {row.album_title
                        ? <div>{row.album_title}</div>
                        : row.disc_temp_name
                          ? <div>{row.disc_temp_name}</div>
                          : <span className="catalogue-dim">—</span>}
                      {row.disc_fingerprint && (
                        <div className="catalogue-meta catalogue-mono">{row.disc_fingerprint}</div>
                      )}
                    </td>
                    <td>
                      {row.album_artist
                        ? <span>{row.album_artist}</span>
                        : <span className="catalogue-dim">—</span>}
                    </td>
                    <td>
                      <span className={tracksMissing ? "catalogue-warn" : ""}>
                        {row.titled_tracks} / {row.track_count} titled
                      </span>
                    </td>
                    <td><MbCell row={row} /></td>
                    <td>
                      {row.disc_ripped_at ? (
                        <>
                          <div>{formatDate(row.disc_ripped_at)}</div>
                          {row.disc_rip_attempt_count > 1 && (
                            <div className="catalogue-meta">
                              {row.disc_rip_attempt_count} attempts
                            </div>
                          )}
                        </>
                      ) : <span className="catalogue-dim">—</span>}
                    </td>
                    <td><QualityBadge row={row} /></td>
                    <td className="catalogue-actions-cell">
                      {row.identified && (
                        <button
                          className="catalogue-reidentify-btn"
                          onClick={() => handleReidentify(row.disc_id)}
                          disabled={reidentifyLoadingId === row.disc_id}
                          title="Re-open identification panel to change cover or correct names"
                        >
                          {reidentifyLoadingId === row.disc_id ? "…" : "Re-identify"}
                        </button>
                      )}
                      {row.mb_lookup_status === "error" && (
                        <button
                          className="catalogue-reidentify-btn"
                          onClick={() => handleRetryLookup(row.disc_id)}
                          disabled={retryLookupLoadingId === row.disc_id}
                          title="Retry MusicBrainz lookup for this disc"
                        >
                          {retryLookupLoadingId === row.disc_id ? "…" : "Retry lookup"}
                        </button>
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
                );
              })}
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
            fetchRows(filter, dirty, search, sort);
          }}
        />
      )}

      {reidentifyDisc && (
        <CdIdentifyPanel
          disc={reidentifyDisc}
          onConfirm={() => {
            const discId = reidentifyDisc?.id;
            setReidentifyDisc(null);
            if (discId) startArtworkPoll(discId);
            fetchRows(filter, dirty, search, sort);
          }}
          onSkip={() => setReidentifyDisc(null)}
        />
      )}
    </div>
  );
}
