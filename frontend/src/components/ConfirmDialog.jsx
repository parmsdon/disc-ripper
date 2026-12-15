import React from "react";

export default function ConfirmDialog({ title, message, confirmLabel = "Confirm", onConfirm, onCancel, destructive = false }) {
  return (
    <div style={{
      position: "fixed", inset: 0, background: "rgba(0,0,0,0.55)", zIndex: 1000,
      display: "flex", alignItems: "center", justifyContent: "center",
    }}>
      <div style={{
        background: "var(--bg, #1a1a1a)", border: "1px solid var(--border)", borderRadius: 8,
        padding: "20px 24px", maxWidth: 440, width: "90%", boxShadow: "0 8px 32px rgba(0,0,0,0.5)",
      }}>
        <div style={{ fontWeight: 700, fontSize: 15, marginBottom: 10 }}>{title}</div>
        <div style={{ fontSize: 13, color: "var(--text-muted, #aaa)", marginBottom: 20, lineHeight: 1.5 }}>
          {message}
        </div>
        <div style={{ display: "flex", gap: 10, justifyContent: "flex-end" }}>
          <button onClick={onCancel} style={{ padding: "6px 16px", cursor: "pointer" }}>Cancel</button>
          <button
            onClick={onConfirm}
            className={destructive ? "ripping-pause" : "ripping-toggle"}
            style={{ padding: "6px 16px" }}
          >
            {confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}
