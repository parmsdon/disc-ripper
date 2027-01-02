import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api/client";
import CdIdentifyPanel from "./CdIdentifyPanel.jsx";
import ConfirmDialog from "../components/ConfirmDialog";
import RescueStorageBar from "../components/RescueStorageBar";

function IssueTable({ columns, rows }) {
  return (
    <table className="audit-table">
      <thead>
        <tr>
          {columns.map((c) => <th key={c}>{c}</th>)}
        </tr>
      </thead>
      <tbody>
        {rows.map((row, i) => (
          <tr key={i}>
            {row.map((cell, j) => <td key={j}>{cell}</td>)}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function ActionRow({ loading, loadingLabel, onClick, label, result, formatResult }) {
  return (
    <div className="audit-action-row">
      <button className="audit-action-btn" onClick={onClick} disabled={loading}>
        {loading ? loadingLabel : label}
      </button>
      {result && !result.error && (
        <span className="audit-action-result">{formatResult(result)}</span>
      )}
      {result?.error && (
        <span className="audit-action-result audit-action-error">Error: {result.error}</span>
      )}
    </div>
  );
}

function useAction(apiFn) {
  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState(null);

  async function run() {
    setLoading(true);
    setResult(null);
    try {
      const r = await apiFn();
      setResult(r);
      return r;
    } catch (e) {
      setResult({ error: e.message });
    } finally {
      setLoading(false);
    }
  }

  return { loading, result, run };
}

function fmtBytes(b) {
  if (b == null) return "—";
  if (b >= 1e9) return `${(b / 1e9).toFixed(1)} GB`;
  if (b >= 1e6) return `${(b / 1e6).toFixed(0)} MB`;
  if (b >= 1e3) return `${(b / 1e3).toFixed(0)} KB`;
  return `${b} B`;
}

function fmtBytesShort(b) {
  if (b == null) return "—";
  if (b >= 1e12) return `${(b / 1e12).toFixed(1)} TB`;
  if (b >= 1e9)  return `${(b / 1e9).toFixed(1)} GB`;
  if (b >= 1e6)  return `${(b / 1e6).toFixed(1)} MB`;
  if (b >= 1e3)  return `${(b / 1e3).toFixed(1)} KB`;
  return `${b} B`;
}

const DISC_STATUS_LABELS = { ripped: "Ripped", error: "Failed", cancelled: "Cancelled", protected: "Protected" };
function discStatusLabel(s) { return DISC_STATUS_LABELS[s] || s || "—"; }

function RescueImageCell({ method, rrs }) {
  if (method === "ddrescue") return <span className="catalogue-dim">Installed</span>;
  if (!rrs) return <span className="catalogue-dim">—</span>;
  const { is_running: isRunning, unreadable_bytes: unreadable, main_title_unreadable_bytes: mainTitle } = rrs;
  if (unreadable == null) return <span className="catalogue-dim">{isRunning ? "Running · " : ""}—</span>;
  if (unreadable === 0)   return <span>{isRunning ? "Running · " : ""}Fully recovered</span>;
  return (
    <span>
      {isRunning ? "Running · " : ""}
      {fmtBytesShort(unreadable)} unread
      {mainTitle != null ? (
        mainTitle > 0
          ? <span style={{ color: "var(--error)" }}> · {fmtBytesShort(mainTitle)} in main title</span>
          : <span style={{ color: "var(--good)" }}> · main title intact</span>
      ) : isRunning ? <span style={{ color: "var(--text)" }}> · main title: pending</span> : null}
    </span>
  );
}

function CheckRow({ groupLabel, name, count, open, onToggle, action, groupStart = false, issueLabel = "issue", children }) {
  const isPending = count === undefined;
  const hasIssues = !isPending && count > 0;

  return (
    <div className={`audit-check-card${groupStart ? " audit-check-card--group-start" : ""}`}>
      <div
        className={`audit-check-row${hasIssues ? " audit-check-row--clickable" : ""}`}
        onClick={hasIssues ? onToggle : undefined}
      >
        <div className="audit-check-group">{groupLabel}</div>
        <div className="audit-check-name">
          {name}
          {hasIssues && (
            <span className="audit-check-chevron">{open ? "▾" : "▸"}</span>
          )}
        </div>
        <div className="audit-check-status">
          {isPending ? (
            <span className="audit-check-pill audit-check-pill--pending">—</span>
          ) : count === 0 ? (
            <span className="audit-check-pill audit-check-pill--clear">All clear ✓</span>
          ) : (
            <span className="audit-check-pill audit-check-pill--issues">
              {count} {count === 1 ? issueLabel : `${issueLabel}s`}
            </span>
          )}
        </div>
      </div>
      {hasIssues && open && (
        <div className="audit-check-detail">
          {action && <div className="audit-check-detail-action">{action}</div>}
          <div className="audit-check-detail-body">{children}</div>
        </div>
      )}
    </div>
  );
}

export default function Audit() {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [openChecks, setOpenChecks] = useState(new Set());
  const [artworkReidentifyDisc, setArtworkReidentifyDisc] = useState(null);
  const [artworkReidentifyLoadingId, setArtworkReidentifyLoadingId] = useState(null);

  const dvdJobs      = useAction(api.createMissingDvdEncodeJobs);
  const cdJobs       = useAction(api.createMissingCdEncodeJobs);
  const fixDvdAssoc  = useAction(api.fixStaleDvdDriveAssociations);
  const fixCdAssoc   = useAction(api.fixStaleCdDriveAssociations);
  const cleanWavDirs = useAction(api.cleanupOrphanedWavDirs);
  const cleanIsoDirs = useAction(api.removeOrphanedIsoDirs);
  const cleanEmptyFailedDirs = useAction(api.cleanupEmptyFailedRawDirs);
  const [isoCleanConfirm, setIsoCleanConfirm] = useState(false);

  // Rescue-clear state
  const [confirmRescueOrphan, setConfirmRescueOrphan] = useState(null); // rf.id | null
  const [confirmRescueStale,  setConfirmRescueStale]  = useState(null); // disc_id | null
  const [clearingRescueOrphanIds, setClearingRescueOrphanIds] = useState(new Set());
  const clearingRescueOrphanIdsRef = useRef(new Set());
  const [clearingRescueStaleIds,  setClearingRescueStaleIds]  = useState(new Set());
  const clearingRescueStaleIdsRef  = useRef(new Set());
  // Rescue files list (item 8) state
  const [confirmRescueFile,   setConfirmRescueFile]   = useState(null); // disc_id | null
  const [confirmClearAll,     setConfirmClearAll]      = useState(false);
  const [clearingRescueFileIds, setClearingRescueFileIds] = useState(new Set());
  const clearingRescueFileIdsRef = useRef(new Set());
  const [clearingAllRescue,   setClearingAllRescue]    = useState(false);

  function computeOpen(d) {
    const keys = new Set();
    if (d.dvd?.possible_duplicates?.length > 0)         keys.add("dvd-possible-dups");
    if (d.dvd?.legacy_fingerprints?.length > 0)         keys.add("dvd-legacy-fps");
    if (d.dvd?.duplicate_discs?.length > 0)            keys.add("dvd-dup-fps");
    if (d.dvd?.missing_iso_files?.length > 0)          keys.add("dvd-missing-iso");
    if (d.dvd?.orphaned_iso_dirs?.length > 0)          keys.add("dvd-orphaned-iso");
    if (d.dvd?.empty_failed_raw_dirs?.length > 0)     keys.add("dvd-empty-failed");
    if (d.dvd?.null_raw_path?.length > 0)              keys.add("dvd-null-raw");
    if (d.dvd?.stale_drive_associations?.length > 0)   keys.add("dvd-stale-assoc");
    if (d.dvd?.missing_encode_jobs?.length > 0)        keys.add("dvd-missing-jobs");
    if (d.dvd?.duplicate_temp_names?.length > 0)       keys.add("dvd-dup-titles");
    if (d.cd?.duplicate_discs?.length > 0)             keys.add("cd-dup-fps");
    if (d.cd?.missing_wav_files?.length > 0)           keys.add("cd-missing-wav");
    if (d.cd?.orphaned_wav_dirs?.length > 0)           keys.add("cd-orphaned-wav");
    if (d.cd?.stale_drive_associations?.length > 0)    keys.add("cd-stale-assoc");
    if (d.cd?.tracks_missing_wav_filename?.length > 0) keys.add("cd-missing-fn");
    if (d.cd?.missing_encode_jobs?.length > 0)         keys.add("cd-missing-jobs");
    if (d.jobs?.stuck_running_jobs?.length > 0)        keys.add("jobs-stuck");
    if (d.catalog?.duplicate_needs_review?.length > 0) keys.add("catalog-dups");
    if (d.rescue?.orphaned_folders?.length > 0)        keys.add("rescue-orphans");
    if (d.rescue?.stale_files?.length > 0)             keys.add("rescue-stale");
    if (d.rescue?.files_with_discs?.length > 0)        keys.add("rescue-files");
    return keys;
  }

  const runAudit = useCallback(() => {
    setLoading(true);
    setError(null);
    api.getAudit()
      .then((d) => { setData(d); setOpenChecks(computeOpen(d)); })
      .catch((e) => setError(e.message))
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => { runAudit(); }, [runAudit]);

  // Poll audit while any rescue clears are in-flight.
  const _totalClearing = clearingRescueOrphanIds.size + clearingRescueStaleIds.size + clearingRescueFileIds.size + (clearingAllRescue ? 1 : 0);
  useEffect(() => {
    if (_totalClearing === 0) return;
    const id = setInterval(() => runAudit(), 2000);
    return () => clearInterval(id);
  }, [_totalClearing, runAudit]);

  // When audit data refreshes, prune IDs that are no longer in the respective lists.
  useEffect(() => {
    const clearingO = clearingRescueOrphanIdsRef.current;
    const clearingS = clearingRescueStaleIdsRef.current;
    if (clearingO.size === 0 && clearingS.size === 0) return;
    const curOrphanIds = new Set((data?.rescue?.orphaned_folders ?? []).map((r) => r.id));
    const doneO = [...clearingO].filter((id) => !curOrphanIds.has(id));
    if (doneO.length > 0) {
      const next = new Set(clearingO);
      doneO.forEach((id) => next.delete(id));
      clearingRescueOrphanIdsRef.current = next;
      setClearingRescueOrphanIds(next);
    }
    const curStaleIds = new Set((data?.rescue?.stale_files ?? []).map((r) => r.disc_id));
    const doneS = [...clearingS].filter((id) => !curStaleIds.has(id));
    if (doneS.length > 0) {
      const next = new Set(clearingS);
      doneS.forEach((id) => next.delete(id));
      clearingRescueStaleIdsRef.current = next;
      setClearingRescueStaleIds(next);
    }
    const clearingF = clearingRescueFileIdsRef.current;
    if (clearingF.size > 0) {
      const curFileIds = new Set((data?.rescue?.files_with_discs ?? []).map((r) => r.disc_id));
      const doneF = [...clearingF].filter((id) => !curFileIds.has(id));
      if (doneF.length > 0) {
        const next = new Set(clearingF);
        doneF.forEach((id) => next.delete(id));
        clearingRescueFileIdsRef.current = next;
        setClearingRescueFileIds(next);
      }
    }
    if (clearingAllRescue) {
      const stillAny = (data?.rescue?.files_with_discs ?? []).length > 0;
      if (!stillAny) setClearingAllRescue(false);
    }
  }, [data, clearingAllRescue]);

  function toggle(key) {
    setOpenChecks((prev) => {
      const next = new Set(prev);
      next.has(key) ? next.delete(key) : next.add(key);
      return next;
    });
  }

  const { summary, dvd, cd, jobs, catalog: cat, import: imp, rescue, datastore } = data ?? {};

  function handleRescueOrphanConfirmed() {
    const rfId = confirmRescueOrphan;
    setConfirmRescueOrphan(null);
    const withId = new Set(clearingRescueOrphanIdsRef.current);
    withId.add(rfId);
    clearingRescueOrphanIdsRef.current = withId;
    setClearingRescueOrphanIds(withId);
    api.rescueClearOrphan(rfId)
      .catch(() => {
        const without = new Set(clearingRescueOrphanIdsRef.current);
        without.delete(rfId);
        clearingRescueOrphanIdsRef.current = without;
        setClearingRescueOrphanIds(without);
      });
  }

  function handleRescueStaleConfirmed() {
    const discId = confirmRescueStale;
    setConfirmRescueStale(null);
    const withId = new Set(clearingRescueStaleIdsRef.current);
    withId.add(discId);
    clearingRescueStaleIdsRef.current = withId;
    setClearingRescueStaleIds(withId);
    api.rescueClearForDisc(discId)
      .catch(() => {
        const without = new Set(clearingRescueStaleIdsRef.current);
        without.delete(discId);
        clearingRescueStaleIdsRef.current = without;
        setClearingRescueStaleIds(without);
      });
  }

  function handleRescueFileConfirmed() {
    const discId = confirmRescueFile;
    setConfirmRescueFile(null);
    const withId = new Set(clearingRescueFileIdsRef.current);
    withId.add(discId);
    clearingRescueFileIdsRef.current = withId;
    setClearingRescueFileIds(withId);
    api.rescueClearForDisc(discId).catch(() => {
      const without = new Set(clearingRescueFileIdsRef.current);
      without.delete(discId);
      clearingRescueFileIdsRef.current = without;
      setClearingRescueFileIds(without);
    });
  }

  function handleClearAllConfirmed() {
    setConfirmClearAll(false);
    setClearingAllRescue(true);
    api.rescueClearAll().catch(() => setClearingAllRescue(false));
  }

  async function handleDvdJobs()      { await dvdJobs.run();      runAudit(); }
  async function handleCdJobs()       { await cdJobs.run();       runAudit(); }
  async function handleFixDvdAssoc()  { await fixDvdAssoc.run();  runAudit(); }
  async function handleFixCdAssoc()   { await fixCdAssoc.run();   runAudit(); }
  async function handleCleanWavDirs() { await cleanWavDirs.run(); runAudit(); }

  async function handleCleanIsoClick() {
    const hasNonEmpty = (dvd?.orphaned_iso_dirs ?? []).some((d) => d.file_count > 0);
    if (hasNonEmpty) { setIsoCleanConfirm(true); return; }
    await cleanIsoDirs.run();
    runAudit();
  }

  async function handleCleanIsoConfirm() {
    setIsoCleanConfirm(false);
    await cleanIsoDirs.run();
    runAudit();
  }

  async function handleCleanEmptyFailed() {
    await cleanEmptyFailedDirs.run();
    runAudit();
  }

  async function handleArtworkReidentify(discId) {
    setArtworkReidentifyLoadingId(discId);
    try {
      const disc = await api.disc(discId);
      setArtworkReidentifyDisc(disc);
    } finally {
      setArtworkReidentifyLoadingId(null);
    }
  }

  const o   = (key) => openChecks.has(key);
  const tog = (key) => () => toggle(key);

  return (
    <div>
      <div className="panel" style={{ marginBottom: 12 }}>
        <div className="panel-heading-row">
          <h2>Audit</h2>
          <button className="audit-run-btn" onClick={runAudit} disabled={loading}>
            {loading ? "Running…" : "Run Audit"}
          </button>
        </div>
        {error && (
          <div className="empty-state" style={{ color: "var(--error)" }}>Error: {error}</div>
        )}
        {summary && (
          <div className="audit-summary">
            <span className={`audit-summary-item${summary.dvd_issues > 0 ? " has-issues" : " clean"}`}>
              DVD: {summary.dvd_issues} issue{summary.dvd_issues !== 1 ? "s" : ""}
            </span>
            <span className={`audit-summary-item${summary.cd_issues > 0 ? " has-issues" : " clean"}`}>
              CD: {summary.cd_issues} issue{summary.cd_issues !== 1 ? "s" : ""}
            </span>
            <span className={`audit-summary-item${summary.job_issues > 0 ? " has-issues" : " clean"}`}>
              Jobs: {summary.job_issues} issue{summary.job_issues !== 1 ? "s" : ""}
            </span>
            <span className={`audit-summary-item${summary.catalog_issues > 0 ? " has-issues" : " clean"}`}>
              Catalog: {summary.catalog_issues} issue{summary.catalog_issues !== 1 ? "s" : ""}
            </span>
            {summary.rescue_issues != null && (
              <span className={`audit-summary-item${summary.rescue_issues > 0 ? " has-issues" : " clean"}`}>
                Rescue: {summary.rescue_issues} issue{summary.rescue_issues !== 1 ? "s" : ""}
              </span>
            )}
            {imp && (
              <span className={`audit-summary-item${imp.imported_unlinked > 0 ? " has-issues" : " clean"}`}
                style={imp.imported_unlinked > 0 ? {
                  color: "var(--warn)",
                  background: "rgba(217,161,60,0.1)",
                  borderColor: "rgba(217,161,60,0.3)",
                } : undefined}>
                {imp.imported_unlinked > 0
                  ? `Import: ${imp.imported_unlinked} unlinked`
                  : "Import: all linked"}
              </span>
            )}
          </div>
        )}
      </div>

      <div className="audit-layout">

        {/* ── DVD ── */}
        <CheckRow groupLabel="DVD" name="Possible duplicate discs"
          count={dvd?.possible_duplicates?.length}
          open={o("dvd-possible-dups")} onToggle={tog("dvd-possible-dups")}
          issueLabel="pair">
          <IssueTable columns={["Disc #", "Title", "Status", "Fingerprint", "Matches", "Other title", "Other status"]}
            rows={(dvd?.possible_duplicates ?? []).map((r) => [
              r.disc_id,
              r.disc_title,
              r.disc_status,
              <code key="fp">{r.disc_fingerprint ?? "—"}</code>,
              `#${r.other_id}`,
              r.other_title ?? "—",
              r.other_status ?? "—",
            ])} />
        </CheckRow>

        <CheckRow groupLabel="" name={
          <>
            Legacy volume-label fingerprints{" "}
            <span className="audit-info-icon" title="These discs have no ISO to compute an ifo: fingerprint from. Delete and re-rip them to get a content-based fingerprint.">ⓘ</span>
          </>
        }
          count={dvd?.legacy_fingerprints?.length}
          open={o("dvd-legacy-fps")} onToggle={tog("dvd-legacy-fps")}
          issueLabel="disc">
          <IssueTable columns={["Disc #", "Title", "Status", "Current fingerprint"]}
            rows={(dvd?.legacy_fingerprints ?? []).map((r) => [
              r.disc_id,
              r.disc_title,
              r.disc_status,
              <code key="fp">{r.disc_fingerprint}</code>,
            ])} />
        </CheckRow>

        <CheckRow groupLabel="" name="Duplicate disc fingerprints"
          count={dvd?.duplicate_discs?.length}
          open={o("dvd-dup-fps")} onToggle={tog("dvd-dup-fps")}>
          <IssueTable columns={["Fingerprint", "Disc IDs", "Titles", "Statuses"]}
            rows={(dvd?.duplicate_discs ?? []).map((r) => [
              <code key="fp">{r.fingerprint}</code>,
              r.disc_ids.join(", "), r.titles.join(", "), r.statuses.join(", "),
            ])} />
        </CheckRow>

        <CheckRow groupLabel="" name="Missing ISO files"
          count={dvd?.missing_iso_files?.length}
          open={o("dvd-missing-iso")} onToggle={tog("dvd-missing-iso")}>
          <IssueTable columns={["Disc ID", "Title", "Status", "raw_path"]}
            rows={(dvd?.missing_iso_files ?? []).map((r) => [
              r.disc_id, r.title, r.status,
              <code key="rp">{r.raw_path}</code>,
            ])} />
        </CheckRow>

        <CheckRow groupLabel="" name="Orphaned raw directories"
          count={dvd?.orphaned_iso_dirs?.length}
          open={o("dvd-orphaned-iso")} onToggle={tog("dvd-orphaned-iso")}
          action={
            <>
              <ActionRow loading={cleanIsoDirs.loading} loadingLabel="Removing…"
                onClick={handleCleanIsoClick} label="Remove Orphaned Directories"
                result={isoCleanConfirm ? null : cleanIsoDirs.result}
                formatResult={(r) => {
                  const n = r.removed_empty + r.removed_nonempty;
                  return `Removed ${n} director${n !== 1 ? "ies" : "y"}${r.errors > 0 ? `, ${r.errors} error(s)` : ""}`;
                }} />
              {isoCleanConfirm && (
                <div className="audit-confirm-block">
                  <div className="audit-confirm-warning">
                    The following directories contain files and will be permanently deleted:
                    <ul className="audit-confirm-list">
                      {(dvd?.orphaned_iso_dirs ?? []).filter((d) => d.file_count > 0).map((d) => (
                        <li key={d.dir_name}>
                          <code>{d.path}</code>
                          {" — "}{d.file_count} file{d.file_count !== 1 ? "s" : ""}
                          {d.size_mb > 0 ? `, ${d.size_mb} MB` : ""}
                        </li>
                      ))}
                    </ul>
                  </div>
                  <div className="audit-confirm-actions">
                    <button className="audit-action-btn audit-action-btn--danger"
                      onClick={handleCleanIsoConfirm} disabled={cleanIsoDirs.loading}>
                      Confirm Delete
                    </button>
                    <button className="audit-action-btn" onClick={() => setIsoCleanConfirm(false)}>
                      Cancel
                    </button>
                  </div>
                </div>
              )}
            </>
          }>
          <IssueTable columns={["Directory", "Path", "Files"]}
            rows={(dvd?.orphaned_iso_dirs ?? []).map((r) => [
              r.dir_name,
              <code key="path">{r.path}</code>,
              r.files.length > 0 ? r.files.join(", ") : <em>empty</em>,
            ])} />
        </CheckRow>

        <CheckRow groupLabel="" name="Empty raw directories for failed discs"
          count={dvd?.empty_failed_raw_dirs?.length}
          open={o("dvd-empty-failed")} onToggle={tog("dvd-empty-failed")}
          action={
            <ActionRow loading={cleanEmptyFailedDirs.loading} loadingLabel="Deleting…"
              onClick={handleCleanEmptyFailed} label="Delete Empty Directories"
              result={cleanEmptyFailedDirs.result}
              formatResult={(r) =>
                r.errors > 0
                  ? `Deleted ${r.deleted}, ${r.errors} error${r.errors !== 1 ? "s" : ""}`
                  : `Deleted ${r.deleted} director${r.deleted !== 1 ? "ies" : "y"}`
              } />
          }>
          <IssueTable columns={["Disc ID", "Title", "Path"]}
            rows={(dvd?.empty_failed_raw_dirs ?? []).map((r) => [
              r.disc_id, r.title, <code key="p">{r.path}</code>,
            ])} />
        </CheckRow>

        <CheckRow groupLabel="" name="Missing raw_path (ripped/done)"
          count={dvd?.null_raw_path?.length}
          open={o("dvd-null-raw")} onToggle={tog("dvd-null-raw")}>
          <IssueTable columns={["Disc ID", "Title", "Status"]}
            rows={(dvd?.null_raw_path ?? []).map((r) => [r.disc_id, r.title, r.status])} />
        </CheckRow>

        <CheckRow groupLabel="" name="Stale drive associations"
          count={dvd?.stale_drive_associations?.length}
          open={o("dvd-stale-assoc")} onToggle={tog("dvd-stale-assoc")}
          action={
            <ActionRow loading={fixDvdAssoc.loading} loadingLabel="Fixing…"
              onClick={handleFixDvdAssoc} label="Fix Stale Associations"
              result={fixDvdAssoc.result}
              formatResult={(r) => `Fixed ${r.fixed} association${r.fixed !== 1 ? "s" : ""}`} />
          }>
          <IssueTable columns={["Disc ID", "Title", "Status", "Drive ID", "Drive Label"]}
            rows={(dvd?.stale_drive_associations ?? []).map((r) => [
              r.disc_id, r.title, r.status, r.drive_id, r.drive_label || "—",
            ])} />
        </CheckRow>

        <CheckRow groupLabel="" name="Missing encode jobs"
          count={dvd?.missing_encode_jobs?.length}
          open={o("dvd-missing-jobs")} onToggle={tog("dvd-missing-jobs")}
          action={
            <ActionRow loading={dvdJobs.loading} loadingLabel="Creating…"
              onClick={handleDvdJobs} label="Create Missing DVD Encode Jobs"
              result={dvdJobs.result}
              formatResult={(r) => `Created ${r.jobs_created} job${r.jobs_created !== 1 ? "s" : ""}`} />
          }>
          <IssueTable columns={["Disc ID", "Title", "Missing Profiles"]}
            rows={(dvd?.missing_encode_jobs ?? []).map((r) => [
              r.disc_id, r.temp_name,
              r.missing_profiles.map((p) => p.name).join(", "),
            ])} />
        </CheckRow>

        <CheckRow groupLabel="" name="Duplicate working titles"
          count={dvd?.duplicate_temp_names?.length}
          open={o("dvd-dup-titles")} onToggle={tog("dvd-dup-titles")}>
          <IssueTable columns={["Working Title", "Count", "Disc IDs"]}
            rows={(dvd?.duplicate_temp_names ?? []).map((r) => [
              r.temp_name, r.count, r.disc_ids.join(", "),
            ])} />
        </CheckRow>

        {/* ── CD ── */}
        <CheckRow groupLabel="CD" name="Duplicate disc fingerprints"
          groupStart count={cd?.duplicate_discs?.length}
          open={o("cd-dup-fps")} onToggle={tog("cd-dup-fps")}>
          <IssueTable columns={["Fingerprint", "Disc IDs", "Titles", "Statuses"]}
            rows={(cd?.duplicate_discs ?? []).map((r) => [
              <code key="fp">{r.fingerprint}</code>,
              r.disc_ids.join(", "), r.titles.join(", "), r.statuses.join(", "),
            ])} />
        </CheckRow>

        <CheckRow groupLabel="" name="Missing WAV files"
          count={cd?.missing_wav_files?.length}
          open={o("cd-missing-wav")} onToggle={tog("cd-missing-wav")}>
          <IssueTable columns={["Disc ID", "Title", "Track", "WAV file", "raw_path"]}
            rows={(cd?.missing_wav_files ?? []).map((r) => [
              r.disc_id, r.title, r.track_number,
              <code key="wav">{r.wav_filename}</code>,
              <code key="rp">{r.raw_path}</code>,
            ])} />
        </CheckRow>

        <CheckRow groupLabel="" name="Orphaned WAV directories"
          count={cd?.orphaned_wav_dirs?.length}
          open={o("cd-orphaned-wav")} onToggle={tog("cd-orphaned-wav")}
          action={
            <ActionRow loading={cleanWavDirs.loading} loadingLabel="Deleting…"
              onClick={handleCleanWavDirs} label="Delete Orphaned Directories"
              result={cleanWavDirs.result}
              formatResult={(r) =>
                r.errors > 0
                  ? `Deleted ${r.deleted}, ${r.errors} error${r.errors !== 1 ? "s" : ""}`
                  : `Deleted ${r.deleted} director${r.deleted !== 1 ? "ies" : "y"}`
              } />
          }>
          <IssueTable columns={["Directory", "Path"]}
            rows={(cd?.orphaned_wav_dirs ?? []).map((r) => [
              r.dir_name,
              <code key="path">{r.path}</code>,
            ])} />
        </CheckRow>

        <CheckRow groupLabel="" name="Stale drive associations"
          count={cd?.stale_drive_associations?.length}
          open={o("cd-stale-assoc")} onToggle={tog("cd-stale-assoc")}
          action={
            <ActionRow loading={fixCdAssoc.loading} loadingLabel="Fixing…"
              onClick={handleFixCdAssoc} label="Fix Stale Associations"
              result={fixCdAssoc.result}
              formatResult={(r) => `Fixed ${r.fixed} association${r.fixed !== 1 ? "s" : ""}`} />
          }>
          <IssueTable columns={["Disc ID", "Title", "Status", "Drive ID", "Drive Label"]}
            rows={(cd?.stale_drive_associations ?? []).map((r) => [
              r.disc_id, r.title, r.status, r.drive_id, r.drive_label || "—",
            ])} />
        </CheckRow>

        <CheckRow groupLabel="" name="Tracks with missing WAV filename"
          count={cd?.tracks_missing_wav_filename?.length}
          open={o("cd-missing-fn")} onToggle={tog("cd-missing-fn")}>
          <IssueTable columns={["Disc ID", "Title", "Status", "Tracks", "Missing"]}
            rows={(cd?.tracks_missing_wav_filename ?? []).map((r) => [
              r.disc_id, r.title, r.status, r.track_count, r.missing_count,
            ])} />
        </CheckRow>

        <CheckRow groupLabel="" name="Missing encode jobs"
          count={cd?.missing_encode_jobs?.length}
          open={o("cd-missing-jobs")} onToggle={tog("cd-missing-jobs")}
          action={
            <ActionRow loading={cdJobs.loading} loadingLabel="Creating…"
              onClick={handleCdJobs} label="Create Missing CD Encode Jobs"
              result={cdJobs.result}
              formatResult={(r) => `Created ${r.jobs_created} job${r.jobs_created !== 1 ? "s" : ""}`} />
          }>
          <IssueTable columns={["Disc ID", "Title", "Missing Profiles", "Tracks Affected"]}
            rows={(cd?.missing_encode_jobs ?? []).map((r) => [
              r.disc_id, r.temp_name,
              r.missing_profiles.map((p) => p.name).join(", "),
              r.affected_tracks,
            ])} />
        </CheckRow>

        <CheckRow groupLabel="" name="Missing artwork"
          count={cd?.missing_artwork?.length}
          issueLabel="missing"
          open={o("cd-missing-artwork")} onToggle={tog("cd-missing-artwork")}>
          <IssueTable columns={["Disc ID", "Album", "Artist", "Action"]}
            rows={(cd?.missing_artwork ?? []).map((r) => [
              r.disc_id,
              r.title,
              r.artist || "—",
              <button
                key={r.disc_id}
                className="catalogue-reidentify-btn"
                onClick={() => handleArtworkReidentify(r.disc_id)}
                disabled={artworkReidentifyLoadingId === r.disc_id}
              >
                {artworkReidentifyLoadingId === r.disc_id ? "…" : "Re-identify"}
              </button>,
            ])} />
        </CheckRow>

        {/* ── Jobs ── */}
        <CheckRow groupLabel="Jobs" name="Stuck in running state"
          groupStart count={jobs?.stuck_running_jobs?.length}
          open={o("jobs-stuck")} onToggle={tog("jobs-stuck")}>
          <IssueTable columns={["Job ID", "Disc ID", "Title", "Drive ID", "Started At", "Last Progress", "Reason"]}
            rows={(jobs?.stuck_running_jobs ?? []).map((r) => [
              r.job_id, r.disc_id, r.disc_title, r.drive_id ?? "—",
              r.started_at
                ? new Date(r.started_at + (r.started_at.endsWith("Z") ? "" : "Z")).toLocaleString("en-GB", {
                    day: "numeric", month: "short", year: "numeric",
                    hour: "2-digit", minute: "2-digit",
                  })
                : "—",
              r.last_progress
                ? new Date(r.last_progress + (r.last_progress.endsWith("Z") ? "" : "Z")).toLocaleString("en-GB", {
                    day: "numeric", month: "short", year: "numeric",
                    hour: "2-digit", minute: "2-digit",
                  })
                : "—",
              r.stuck_reason ?? "—",
            ])} />
        </CheckRow>

        {/* ── Catalog ── */}
        <CheckRow groupLabel="Catalog" name="Duplicate entries needing review"
          groupStart count={cat?.duplicate_needs_review?.length}
          open={o("catalog-dups")} onToggle={tog("catalog-dups")}>
          {(cat?.duplicate_needs_review ?? []).map((group) => (
            <div key={group.group_key} className="audit-dup-group">
              <IssueTable
                columns={["#", "Title", "Year", "Edition", "Std", "Regions", "Role", "Library suffix"]}
                rows={group.entries.map((e) => [
                  e.collection_number != null ? `#${e.collection_number}` : "—",
                  e.title, e.year ?? "—",
                  e.edition || <em>standard</em>,
                  e.video_standard || "—", e.region_codes || "—",
                  e.role,
                  e.link_suffix ? <code key="ls">{e.link_suffix}</code> : <em>plain name</em>,
                ])}
              />
            </div>
          ))}
        </CheckRow>

        {/* ── Rescue ── */}
        {rescue?.storage?.total_bytes != null && (
          <div className="audit-check-card audit-check-card--group-start">
            <div className="audit-check-row">
              <div className="audit-check-group">Rescue</div>
              <div style={{ flex: 1, minWidth: 0 }}>
                <RescueStorageBar
                  totalBytes={rescue.storage.total_bytes}
                  freeBytes={rescue.storage.free_bytes}
                  filesTotalBytes={rescue.storage.files_total_bytes}
                  filesDiscCount={rescue.storage.files_disc_count}
                />
              </div>
            </div>
          </div>
        )}
        {datastore?.storage?.total_bytes != null && (
          <div className="audit-check-card audit-check-card--group-start">
            <div className="audit-check-row">
              <div className="audit-check-group">Datastore</div>
              <div style={{ flex: 1, minWidth: 0 }}>
                <RescueStorageBar
                  label="Datastore:"
                  totalBytes={datastore.storage.total_bytes}
                  freeBytes={datastore.storage.free_bytes}
                />
              </div>
            </div>
          </div>
        )}

        <CheckRow groupLabel={rescue?.storage?.total_bytes != null ? "" : "Rescue"} name="Orphaned rescue folders"
          groupStart={rescue?.storage?.total_bytes == null} count={rescue?.orphaned_folders?.length}
          open={o("rescue-orphans")} onToggle={tog("rescue-orphans")}
          issueLabel="folder">
          <IssueTable columns={["Folder", "Size", "Action"]}
            rows={(rescue?.orphaned_folders ?? []).map((r) => [
              <code key="f">{r.folder}</code>,
              fmtBytes(r.total_bytes),
              clearingRescueOrphanIds.has(r.id)
                ? <span key="a" className="catalogue-clearing" style={{ opacity: 0.6, fontSize: 12 }}>clearing…</span>
                : <button key="a" className="catalogue-delete-btn" onClick={() => setConfirmRescueOrphan(r.id)}>Clear</button>,
            ])} />
        </CheckRow>

        <CheckRow groupLabel="" name="Rescue files no longer needed"
          count={rescue?.stale_files?.length}
          open={o("rescue-stale")} onToggle={tog("rescue-stale")}
          issueLabel="disc">
          <IssueTable columns={["Disc", "Size", "Action"]}
            rows={(rescue?.stale_files ?? []).map((r) => [
              `#${r.disc_id} ${r.disc_title}`,
              fmtBytes(r.total_bytes),
              clearingRescueStaleIds.has(r.disc_id)
                ? <span key="a" className="catalogue-clearing" style={{ opacity: 0.6, fontSize: 12 }}>clearing…</span>
                : <button key="a" className="catalogue-delete-btn" onClick={() => setConfirmRescueStale(r.disc_id)}>Clear</button>,
            ])} />
        </CheckRow>

        <CheckRow groupLabel="" name="All discs with rescue files"
          count={rescue?.files_with_discs?.length}
          open={o("rescue-files")} onToggle={tog("rescue-files")}
          issueLabel="disc"
          action={rescue?.files_with_discs?.length > 0 && (
            <button
              className="catalogue-delete-btn"
              style={{ marginBottom: 6 }}
              disabled={clearingAllRescue}
              onClick={() => setConfirmClearAll(true)}
            >
              {clearingAllRescue ? "Clearing…" : `Clear all rescue files (${fmtBytes((rescue?.files_with_discs ?? []).reduce((s, r) => s + (r.total_bytes ?? 0), 0))})`}
            </button>
          )}>
          <IssueTable columns={["Disc", "Rescue image", "Drives", "Last seen", "Size", "Last run", "Action"]}
            rows={(rescue?.files_with_discs ?? []).map((r) => [
              `#${r.disc_id} ${r.disc_title}`,
              <RescueImageCell key="ri" method={r.disc_rip_method} rrs={r.rescue_run_summary} />,
              r.rescue_drives || "—",
              r.last_seen_drive_label
                ? <span key="ls">
                    {r.last_seen_drive_label}{r.disc_in_drive ? " · in drive" : ""}
                    {r.last_seen_at && (
                      <><br /><span style={{ fontSize: 11, color: "var(--text-dim)" }}>
                        {new Date(r.last_seen_at + (r.last_seen_at.endsWith("Z") ? "" : "Z")).toLocaleString("en-GB", {
                          day: "numeric", month: "short",
                          hour: "2-digit", minute: "2-digit",
                        })}
                      </span></>
                    )}
                  </span>
                : "—",
              fmtBytes(r.total_bytes),
              r.last_run_at
                ? new Date(r.last_run_at + (r.last_run_at.endsWith("Z") ? "" : "Z")).toLocaleString("en-GB", {
                    day: "numeric", month: "short", year: "numeric",
                    hour: "2-digit", minute: "2-digit",
                  })
                : "—",
              r.run_in_progress
                ? <span key="a" style={{ opacity: 0.6, fontSize: 12 }}>run in progress</span>
                : clearingRescueFileIds.has(r.disc_id)
                  ? <span key="a" className="catalogue-clearing" style={{ opacity: 0.6, fontSize: 12 }}>clearing…</span>
                  : <button key="a" className="catalogue-delete-btn" onClick={() => setConfirmRescueFile(r.disc_id)}>Clear</button>,
            ])} />
        </CheckRow>

        {/* ── Import (informational) ── */}
        {imp && (
          <div className="audit-check-card audit-check-card--group-start">
            <div className="audit-check-row">
              <div className="audit-check-group">Import</div>
              <div className="audit-import-counts">
                <span>
                  <strong>{imp.legacy_waiting}</strong>
                  <span className="text-dim"> waiting in legacy/</span>
                </span>
                <span>
                  <strong>{imp.imported_discs}</strong>
                  <span className="text-dim"> imported discs</span>
                </span>
                <span>
                  <strong>{imp.imported_unlinked}</strong>
                  <span className="text-dim"> unlinked</span>
                  {imp.imported_unlinked > 0 && (
                    <span className="text-dim"> — link in Identification tab</span>
                  )}
                </span>
              </div>
              <div className="audit-check-status">
                {imp.imported_unlinked > 0 ? (
                  <span className="audit-check-pill audit-check-pill--issues">
                    {imp.imported_unlinked} unlinked
                  </span>
                ) : (
                  <span className="audit-check-pill audit-check-pill--clear">All clear ✓</span>
                )}
              </div>
            </div>
          </div>
        )}
      </div>

      {confirmRescueOrphan !== null && (() => {
        const r = rescue?.orphaned_folders?.find((x) => x.id === confirmRescueOrphan);
        return (
          <ConfirmDialog
            title="Clear orphaned folder"
            message={`Delete folder ${r?.folder ?? ""}${r?.total_bytes != null ? ` (${fmtBytes(r.total_bytes)})` : ""}? This cannot be undone.`}
            confirmLabel="Delete"
            destructive
            onConfirm={handleRescueOrphanConfirmed}
            onCancel={() => setConfirmRescueOrphan(null)}
          />
        );
      })()}

      {confirmRescueStale !== null && (() => {
        const r = rescue?.stale_files?.find((x) => x.disc_id === confirmRescueStale);
        return (
          <ConfirmDialog
            title="Clear rescue files"
            message={`Delete rescue files for #${r?.disc_id} ${r?.disc_title ?? ""}${r?.total_bytes != null ? ` (${fmtBytes(r.total_bytes)})` : ""}? Rescue progress will be lost.`}
            confirmLabel="Delete"
            destructive
            onConfirm={handleRescueStaleConfirmed}
            onCancel={() => setConfirmRescueStale(null)}
          />
        );
      })()}

      {confirmRescueFile !== null && (() => {
        const r = rescue?.files_with_discs?.find((x) => x.disc_id === confirmRescueFile);
        return (
          <ConfirmDialog
            title="Clear rescue files"
            message={`Delete rescue files for #${r?.disc_id} ${r?.disc_title ?? ""}${r?.total_bytes != null ? ` (${fmtBytes(r.total_bytes)})` : ""}? Rescue progress will be lost.`}
            confirmLabel="Delete"
            destructive
            onConfirm={handleRescueFileConfirmed}
            onCancel={() => setConfirmRescueFile(null)}
          />
        );
      })()}

      {confirmClearAll && (() => {
        const total = (rescue?.files_with_discs ?? []).reduce((s, r) => s + (r.total_bytes ?? 0), 0);
        const count = (rescue?.files_with_discs ?? []).length;
        const inProgress = (rescue?.files_with_discs ?? []).filter((r) => r.run_in_progress).length;
        return (
          <ConfirmDialog
            title="Clear all rescue files"
            message={`Delete rescue files for all ${count} disc${count !== 1 ? "s" : ""} (${fmtBytes(total)} total)?${inProgress > 0 ? ` ${inProgress} disc${inProgress !== 1 ? "s" : ""} with an active run will be skipped.` : ""} Rescue progress will be lost.`}
            confirmLabel="Delete all"
            destructive
            onConfirm={handleClearAllConfirmed}
            onCancel={() => setConfirmClearAll(false)}
          />
        );
      })()}

      {artworkReidentifyDisc && (
        <CdIdentifyPanel
          disc={artworkReidentifyDisc}
          onConfirm={() => { setArtworkReidentifyDisc(null); runAudit(); }}
          onSkip={() => setArtworkReidentifyDisc(null)}
        />
      )}
    </div>
  );
}
