import React from "react";
import {
  History,
  X,
  Trash2,
  Upload,
  Clock,
  RefreshCw,
  BookmarkPlus,
  CheckCircle2,
  AlertCircle,
  Code2,
} from "lucide-react";

function formatRemaining(seconds) {
  if (!Number.isFinite(seconds) || seconds <= 0) return "Expiring soon";
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor((seconds % 86400) / 3600);
  if (days >= 1) return `${days}d ${hours}h left`;
  const mins = Math.max(1, Math.floor((seconds % 3600) / 60));
  return hours >= 1 ? `${hours}h ${mins}m left` : `${mins}m left`;
}

function formatModeLabel(mode) {
  if (mode === "solve") return "Solve";
  if (mode === "regenerate") return "Rewrite";
  if (mode === "manual") return "Saved";
  return "Audit";
}

export default function HistoryDrawer({
  open,
  onClose,
  entries,
  loading,
  userEmail,
  canSaveCurrent,
  onSaveCurrent,
  onRefresh,
  onLoadEntry,
  onDeleteEntry,
}) {
  if (!open) return null;

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-slate-950/75 backdrop-blur-xs">
      <div className="flex h-full w-full max-w-lg flex-col border-l border-slate-800 bg-slate-900 shadow-2xl">
        {/* Header */}
        <div className="flex items-center justify-between border-b border-slate-800 px-4 py-3.5">
          <div className="space-y-0.5">
            <div className="flex items-center gap-2">
              <History className="h-4 w-4 text-emerald-400" />
              <h2 className="text-sm font-bold text-white">
                My Code History
              </h2>
              <span className="rounded-full border border-emerald-500/35 bg-emerald-500/10 px-2 py-0.5 text-[10px] font-semibold text-emerald-300">
                5-Day Auto-Delete
              </span>
            </div>
            <p className="text-[11px] text-slate-400 truncate max-w-[330px]">
              Private to <span className="font-mono text-slate-300">{userEmail}</span> · Auto-purged 5 days after saving.
            </p>
          </div>

          <div className="flex items-center gap-1.5">
            <button
              type="button"
              onClick={onRefresh}
              disabled={loading}
              className="rounded-lg border border-slate-700 bg-slate-800 p-1.5 text-slate-300 hover:bg-slate-700 transition cursor-pointer"
              title="Refresh history"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
            </button>
            <button
              type="button"
              onClick={onClose}
              className="rounded-lg border border-slate-700 bg-slate-800 p-1.5 text-slate-300 hover:text-white transition cursor-pointer"
              title="Close drawer"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>

        {/* Save Current Bar */}
        <div className="flex items-center justify-between gap-2 border-b border-slate-800 bg-slate-950/60 px-4 py-2.5">
          <span className="text-[11px] text-slate-400">
            Completed runs auto-save here for 5 days.
          </span>
          <button
            type="button"
            onClick={onSaveCurrent}
            disabled={!canSaveCurrent}
            className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/40 bg-emerald-500/15 px-2.5 py-1 text-[11px] font-semibold text-emerald-200 hover:bg-emerald-500/25 disabled:opacity-40 disabled:cursor-not-allowed transition cursor-pointer"
          >
            <BookmarkPlus className="h-3.5 w-3.5" />
            <span>Save Current</span>
          </button>
        </div>

        {/* Entries List */}
        <div className="flex-1 overflow-y-auto p-3.5 space-y-2.5">
          {loading && entries.length === 0 ? (
            <div className="py-12 text-center text-xs text-slate-400">
              Loading your saved history...
            </div>
          ) : entries.length === 0 ? (
            <div className="rounded-xl border border-slate-800 bg-slate-950/60 p-6 text-center space-y-1.5">
              <Code2 className="mx-auto h-6 w-6 text-slate-500" />
              <p className="text-xs font-medium text-slate-300">
                No saved snippets yet
              </p>
              <p className="text-[11px] text-slate-500">
                Run Analyze Similarity, Refactor &amp; Verify, or Solve Spec — or click Save Current above. Entries stay private to you for 5 days.
              </p>
            </div>
          ) : (
            entries.map((item) => {
              const hasDelta =
                typeof item.original_score === "number" &&
                typeof item.clean_score === "number" &&
                item.original_score !== item.clean_score;

              return (
                <div
                  key={item.id}
                  className="rounded-xl border border-slate-800 bg-slate-950/75 p-3 space-y-2 hover:border-slate-700 transition"
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0 space-y-1">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="rounded bg-cyan-500/15 border border-cyan-500/30 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-cyan-300">
                          {item.language}
                        </span>
                        <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] font-semibold uppercase text-slate-300">
                          {formatModeLabel(item.mode)}
                        </span>
                        {item.model && (
                          <span className="rounded bg-slate-900 border border-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-slate-400">
                            {item.model} · {item.thinking_level || "LOW"}
                          </span>
                        )}
                      </div>
                      <h3 className="truncate text-xs font-semibold text-slate-100">
                        {item.title || `${item.language} snippet`}
                      </h3>
                    </div>

                    <div className="flex items-center gap-1 shrink-0">
                      <button
                        type="button"
                        onClick={() => onLoadEntry(item)}
                        className="inline-flex items-center gap-1 rounded-md bg-emerald-600 px-2 py-1 text-[11px] font-semibold text-white hover:bg-emerald-500 transition cursor-pointer"
                        title="Load code & problem back into workspace"
                      >
                        <Upload className="h-3 w-3" />
                        <span>Load</span>
                      </button>
                      <button
                        type="button"
                        onClick={() => onDeleteEntry(item.id)}
                        className="rounded-md border border-slate-800 bg-slate-900 p-1 text-slate-400 hover:border-rose-500/40 hover:text-rose-300 transition cursor-pointer"
                        title="Delete from history"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  </div>

                  {/* Preview */}
                  <pre className="max-h-20 overflow-hidden rounded-lg border border-slate-800/80 bg-slate-900/90 p-2 font-mono text-[10px] text-slate-400 whitespace-pre-wrap break-all">
                    {(item.clean_code || item.original_code || "").slice(0, 220)}
                  </pre>

                  {/* Footer metadata */}
                  <div className="flex flex-wrap items-center justify-between gap-2 text-[10px] text-slate-400">
                    <div className="flex items-center gap-2 font-mono">
                      {hasDelta ? (
                        <span className="text-emerald-300 font-semibold">
                          Risk: {item.original_score}% → {item.clean_score}%
                        </span>
                      ) : typeof item.clean_score === "number" ? (
                        <span className="inline-flex items-center gap-1 text-slate-300">
                          {item.passed ? (
                            <CheckCircle2 className="h-3 w-3 text-emerald-400" />
                          ) : (
                            <AlertCircle className="h-3 w-3 text-amber-400" />
                          )}
                          Risk: {item.clean_score}%
                        </span>
                      ) : null}
                    </div>

                    <span className="inline-flex items-center gap-1 text-amber-300/90">
                      <Clock className="h-3 w-3" />
                      {formatRemaining(item.expires_in_seconds)}
                    </span>
                  </div>
                </div>
              );
            })
          )}
        </div>
      </div>
    </div>
  );
}
