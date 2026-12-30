import React, { useEffect, useRef, useState, useCallback } from "react";
import { api } from "../api/client";

const SEARCH_DEBOUNCE_MS = 300;
const SORT_OPTIONS = [["default", "Sort: Default"], ["name", "Sort: Name"], ["status", "Sort: Status"]];

const STATUS_FILTERS = ["all", "running", "queued", "done", "error"];
const STATUS_LABEL = { all: "All", running: "Running", queued: "Queued", done: "Complete", error: "Error" };

function EncoderToggle({ enabled, saving, onToggle }) {
  return (
    <button
      className={`ripping-toggle${enabled ? " active" : ""}`}
      onClick={onToggle}
      disabled={saving}
      title={enabled ? "CD encoding enabled — click to disable" : "CD encoding disabled — click to enable"}
    >
      {enabled ? "Encoding On" : "Encoding Off"}
    </button>
  );
}

function MaxEncodersControl({ value, saving, onChange }) {
  function update(next) {
    const clamped = Math.max(1, next);
    if (clamped === value) return;
    onChange(clamped);
  }
  return (
    <div className="control-bar-group">
      <span className="control-bar-label">Max CD encoders:</span>
      <button onClick={() => update(value - 1)} disabled={saving || value <= 1}>−</button>
      <input
        type="number"
        min="1"
        className="max-rippers-input"
        value={value}
        disabled={saving}
        onChange={(e) => {
          const n = parseInt(e.target.value, 10);
          if (!Number.isNaN(n)) update(n);
        }}
      />
      <button onClick={() => update(value + 1)} disabled={saving}>+</button>
    </div>
  );
}

function StatsPills({ stats }) {
  if (!stats) return null;
  const s = stats.cd;
  return (
    <div className="encoder-stats">
      {s.running > 0 && <span className="encoder-stat-pill running">{s.running} running</span>}
      {s.queued > 0  && <span className="encoder-stat-pill queued">{s.queued} queued</span>}
      {s.done > 0    && <span className="encoder-stat-pill done">{s.done} complete</span>}
      {s.error > 0   && <span className="encoder-stat-pill error">{s.error} error{s.error !== 1 ? "s" : ""}</span>}
      {s.running === 0 && s.queued === 0 && s.done === 0 && s.error === 0 && (
        <span className="encoder-stat-pill idle">No jobs</span>
      )}
    </div>
  );
}

function EncodeProgressCell({ job }) {
  if (job.status === "running") {
    const pct = job.progress_percent ?? 0;
    return (
      <div className="encoder-progress">
        <div className="progress-bar-track">
          <div className="progress-bar-fill" style={{ width: `${pct}%` }} />
        </div>
        <span className="progress-bar-label">{pct}%</span>
      </div>
    );
  }
  if (job.status === "done") return <span className="encoder-done-pct">100%</span>;
  if (job.status === "error") {
    return (
      <span className="error-hint" title={job.error_message}>
        {job.error_message ? job.error_message.slice(0, 60) + (job.error_message.length > 60 ? "…" : "") : "Error"}
      </span>
    );
  }
  return <span className="text-dim">—</span>;
}

function formatTime(iso) {
  if (!iso) return "—";
  const d = new Date(iso + "Z");
  return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function formatDuration(job) {
  const start = job.started_at ? new Date(job.started_at + "Z") : null;
  const end = job.completed_at ? new Date(job.completed_at + "Z") : null;
  if (!start) return "—";
  const ms = (end || new Date()) - start;
  const secs = Math.floor(ms / 1000);
  if (secs < 60) return `${secs}s`;
  const mins = Math.floor(secs / 60);
  if (mins < 60) return `${mins}m ${secs % 60}s`;
  return `${Math.floor(mins / 60)}h ${mins % 60}m`;
}

function formatEtaSecs(secs) {
  if (secs < 60) return `${Math.round(secs)}s`;
  const m = Math.floor(secs / 60);
  if (m < 60) return `${m}m ${Math.round(secs % 60)}s`;
  return `${Math.floor(m / 60)}h ${m % 60}m`;
}

function EtaCell({ job }) {
  if (job.status !== "running") return null;
  let secs = null;
  if (job.eta_seconds != null) {
    secs = job.eta_seconds;
  } else if (job.progress_percent > 0 && job.started_at) {
    const elapsed = (Date.now() - new Date(job.started_at + "Z")) / 1000;
    secs = elapsed * (100 - job.progress_percent) / job.progress_percent;
  }
  if (secs == null || secs < 0) return <span className="text-dim">—</span>;
  return <span className="encoder-eta">{formatEtaSecs(secs)}</span>;
}

function discLabel(job) {
  const name = job.disc_temp_name || `Disc #${job.disc_id}`;
  if (job.track_number != null) {
    return `${name} / Track ${String(job.track_number).padStart(2, "0")}`;
  }
  return name;
}

function JobsTable({ jobs }) {
  if (jobs.length === 0) {
    return <div className="empty-state">No CD encode jobs yet</div>;
  }
  return (
    <table className="catalogue-table encoder-jobs-table">
      <colgroup>
        <col />
        <col style={{ width: "130px" }} />
        <col style={{ width: "90px" }} />
        <col style={{ width: "160px" }} />
        <col style={{ width: "65px" }} />
        <col style={{ width: "80px" }} />
        <col style={{ width: "80px" }} />
      </colgroup>
      <thead>
        <tr>
          <th>Disc / Track</th>
          <th>Profile</th>
          <th>Status</th>
          <th>Progress</th>
          <th>Started</th>
          <th>Duration</th>
          <th>ETA</th>
        </tr>
      </thead>
      <tbody>
        {jobs.map((job) => (
          <tr key={job.id} className="catalogue-row encoder-job-row">
            <td>
              <span className="encoder-disc-name">{discLabel(job)}</span>
            </td>
            <td>
              <span className="encoder-profile-name">{job.profile_name}</span>
            </td>
            <td>
              <span className={`status-pill ${job.status}`}>{STATUS_LABEL[job.status] ?? job.status}</span>
            </td>
            <td>
              <EncodeProgressCell job={job} />
            </td>
            <td className="encoder-time">{formatTime(job.started_at)}</td>
            <td className="encoder-duration">{formatDuration(job)}</td>
            <td className="encoder-eta-cell"><EtaCell job={job} /></td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export default function CdEncoders() {
  const [jobs, setJobs] = useState(null);
  const [stats, setStats] = useState(null);
  const [encodingEnabled, setEncodingEnabled] = useState(false);
  const [maxEncoders, setMaxEncoders] = useState(2);
  const [savingEnabled, setSavingEnabled] = useState(false);
  const [savingMax, setSavingMax] = useState(false);
  const [maxCooldown, setMaxCooldown] = useState(false);
  const [statusFilter, setStatusFilter] = useState("all");
  const [search, setSearch] = useState("");
  const [sort, setSort] = useState("default");

  // Refs updated synchronously on every render so the interval and debounce always
  // read the current search/sort; no useEffect needed (avoids a timing gap).
  const searchRef = useRef(search);
  const sortRef = useRef(sort);
  searchRef.current = search;
  sortRef.current = sort;

  // Tracks the in-flight AbortController. Poll ticks skip if one exists; user-triggered
  // fetches (search/sort/status change) abort the in-flight request and send fresh.
  const abortRef = useRef(null);

  const fetchJobs = useCallback((opts = {}) => {
    const { skipIfBusy = false } = opts;
    if (skipIfBusy && abortRef.current) return;
    if (abortRef.current) abortRef.current.abort();

    const controller = new AbortController();
    abortRef.current = controller;

    const filter = statusFilter;
    const s = searchRef.current;
    const so = sortRef.current;
    const params = { media_type: "cd" };
    if (filter !== "all") params.status = filter;
    if (s) params.search = s;
    if (so !== "default") params.sort = so;
    api.getEncodeJobs(params, controller.signal)
      .then((data) => {
        if (abortRef.current === controller) abortRef.current = null;
        setJobs(data);
      })
      .catch((err) => {
        if (err.name === "AbortError") return;
        if (abortRef.current === controller) abortRef.current = null;
        setJobs([]);
      });
  }, [statusFilter]);

  const fetchStats = useCallback(() => {
    api.getEncodeStats().then(setStats).catch(() => {});
  }, []);

  useEffect(() => {
    api.getCdEncodingEnabled()
      .then((d) => setEncodingEnabled(d.cd_encoding_enabled))
      .catch(() => {});
    api.getMaxCdEncoders()
      .then((d) => setMaxEncoders(d.max_cd_encoders))
      .catch(() => {});
  }, []);

  useEffect(() => {
    const handle = setTimeout(fetchJobs, SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(handle);
  }, [search, sort, fetchJobs]);

  useEffect(() => {
    fetchJobs();
    fetchStats();
    const iv = setInterval(() => { fetchJobs({ skipIfBusy: true }); fetchStats(); }, 1000);
    return () => {
      clearInterval(iv);
      if (abortRef.current) abortRef.current.abort();
    };
  }, [fetchJobs, fetchStats]);

  async function toggleEnabled() {
    setSavingEnabled(true);
    try {
      const data = await api.setCdEncodingEnabled(!encodingEnabled);
      setEncodingEnabled(data.cd_encoding_enabled);
    } finally {
      setSavingEnabled(false);
    }
  }

  async function changeMax(n) {
    setSavingMax(true);
    try {
      const data = await api.setMaxCdEncoders(n);
      setMaxEncoders(data.max_cd_encoders);
      setMaxCooldown(true);
      setTimeout(() => setMaxCooldown(false), 5000);
    } finally {
      setSavingMax(false);
    }
  }

  return (
    <div>
      <div className="control-bar encoder-header">
        <div className="control-bar-group">
          <span className="control-bar-label">CD Encoding</span>
          <EncoderToggle enabled={encodingEnabled} saving={savingEnabled} onToggle={toggleEnabled} />
        </div>
        <MaxEncodersControl value={maxEncoders} saving={savingMax || maxCooldown} onChange={changeMax} />
        <StatsPills stats={stats} />
      </div>

      <div className="panel">
        <h2>CD Encoders</h2>
        <div className="catalogue-toolbar">
          <div className="catalogue-filter-groups">
            <div className="catalogue-filters">
              {STATUS_FILTERS.map((f) => (
                <button
                  key={f}
                  className={`catalogue-filter-btn${statusFilter === f ? " active" : ""}`}
                  onClick={() => setStatusFilter(f)}
                >
                  {STATUS_LABEL[f] ?? f}
                </button>
              ))}
            </div>
          </div>
          <div className="catalogue-filters">
            {SORT_OPTIONS.map(([key, label]) => (
              <button
                key={key}
                className={`catalogue-filter-btn${sort === key ? " active" : ""}`}
                onClick={() => setSort(key)}
              >
                {label}
              </button>
            ))}
          </div>
          <div className="catalogue-search-wrapper">
            <input
              type="text"
              className="catalog-search-input"
              placeholder="Search disc, artist or track…"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
            {search && (
              <button
                className="catalogue-search-clear"
                onClick={() => setSearch("")}
                title="Clear search"
              >×</button>
            )}
          </div>
        </div>

        <div className="catalogue-count">
          {jobs === null
            ? "Loading…"
            : `Showing ${jobs.length} ${jobs.length === 1 ? "entry" : "entries"}`}
        </div>

        {jobs !== null && <JobsTable jobs={jobs} />}
      </div>
    </div>
  );
}
