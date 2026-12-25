import React from "react";

function _fmt(bytes, dp = 1) {
  if (bytes == null) return "?";
  if (bytes >= 1e12) return `${(bytes / 1e12).toFixed(dp)} TB`;
  if (bytes >= 1e9)  return `${(bytes / 1e9).toFixed(dp)} GB`;
  if (bytes >= 1e6)  return `${(bytes / 1e6).toFixed(dp)} MB`;
  if (bytes >= 1e3)  return `${(bytes / 1e3).toFixed(dp)} KB`;
  return `${bytes} B`;
}

export default function RescueStorageBar({ label = "Rescue disk:", totalBytes, freeBytes, filesTotalBytes, filesDiscCount }) {
  if (totalBytes == null || freeBytes == null) return null;

  const usedBytes = totalBytes - freeBytes;
  const usedPct = totalBytes > 0 ? (usedBytes / totalBytes) * 100 : 0;
  const isRed   = usedPct > 90;
  const isAmber = usedPct > 80;
  const barColor = isRed ? "var(--error)" : isAmber ? "var(--warn)" : "var(--good)";
  const textColor = isRed ? "var(--error)" : isAmber ? "var(--warn)" : "inherit";

  const filesLine = (filesTotalBytes != null && filesDiscCount != null)
    ? ` · rescue files ${_fmt(filesTotalBytes)} for ${filesDiscCount} disc${filesDiscCount !== 1 ? "s" : ""}`
    : "";

  return (
    <div style={{ marginBottom: 10 }}>
      <div className="catalogue-dim" style={{ fontSize: 12, color: textColor }}>
        {label} {_fmt(freeBytes)} free of {_fmt(totalBytes)} ({usedPct.toFixed(0)}% used){filesLine}
      </div>
      <div style={{ height: 3, background: "var(--border)", borderRadius: 2, marginTop: 4 }}>
        <div style={{ width: `${Math.min(100, usedPct).toFixed(1)}%`, height: "100%", background: barColor, borderRadius: 2 }} />
      </div>
    </div>
  );
}
