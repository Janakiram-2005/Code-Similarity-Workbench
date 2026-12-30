import React from "react";
import {
  ShieldCheck,
  Loader2,
  Sparkles,
  ScanSearch,
  Wand2,
  KeyRound,
  AlertTriangle,
  SlidersHorizontal,
  Code2,
  RefreshCw,
  Save,
  Check,
  XCircle,
  LogOut,
  History,
  Cpu,
  Gauge,
  Timer,
} from "lucide-react";

const LANGUAGES = ["C++", "Python", "Java", "JavaScript", "C"];
const THINKING_LEVELS = [
  { id: "LOW", label: "Low" },
  { id: "MEDIUM", label: "Med" },
  { id: "HIGH", label: "High" },
];

export default function TopBar({
  health,
  healthChecking,
  onRefreshHealth,
  user,
  localDevMode,
  activeView,
  onLogout,
  models,
  selectedModel,
  onModelChange,
  thinkingLevel,
  onThinkingLevelChange,
  historyCount,
  onOpenHistory,
  cooldownSeconds,
  language,
  onLanguageChange,
  threshold,
  savedThreshold,
  riskJustSaved,
  onThresholdChange,
  onSaveThreshold,
  runningAction,
  pipelineStatus,
  canRunCode,
  canSolveQuestion,
  onCheckCode,
  onCancelRun,
  onRegenerateCode,
  onSolveFromQuestion,
}) {
  const keyFound = Boolean(health?.key_found);
  const keyValid = health?.key_valid !== false;
  const keyReady = keyFound && keyValid;
  const isRunning = Boolean(runningAction);
  const inCooldown = cooldownSeconds > 0 && !isRunning;
  const actionDisabled = isRunning || inCooldown;
  const hasUnsavedRisk = threshold !== savedThreshold;
  const isAdmin = user?.role === "admin";

  const activeRuntimes = Object.entries(health?.runtimes || {})
    .filter(([, ok]) => ok)
    .map(([lang]) => lang);
  const runtimeLabel = activeRuntimes.length
    ? `Sandbox: ${activeRuntimes.join(", ")}`
    : "Sandbox: Static + Contract";

  const modelOptions = models?.length
    ? models
    : [
        { id: "gemini-3.5-flash-lite", label: "Gemini 3.5 Flash-Lite", badge: "Low Cost" },
        { id: "gemini-3.8-flash", label: "Gemini 3.8 Flash", badge: "Balanced" },
        { id: "gemini-4-hydrogen", label: "Gemini 4 Hydrogen", badge: "Precision" },
        { id: "gemini-4-argon", label: "Gemini 4 Argon", badge: "Heavy" },
      ];

  return (
    <header className="border-b border-slate-800/90 bg-slate-900/90 backdrop-blur supports-[backdrop-filter]:bg-slate-900/75 px-4 py-3">
      <div className="mx-auto flex max-w-[1800px] flex-wrap items-center justify-between gap-2.5">
        {/* Brand + Vertex Pill (No Admin toggle button on main page) */}
        <div className="flex flex-wrap items-center gap-2.5">
          <div className="flex items-center gap-2.5">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-gradient-to-br from-emerald-500/25 to-cyan-500/20 border border-emerald-500/35 text-emerald-400">
              <ShieldCheck className="h-5 w-5" />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <h1 className="text-base font-bold tracking-tight text-white">
                  CodeRefactor AI
                </h1>
                <span className="rounded-md bg-emerald-500/10 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wider text-emerald-300 border border-emerald-500/30">
                  Verified Refactor
                </span>
              </div>
              <p className="text-xs text-slate-400">
                Code Similarity Analyzer &amp; Sandboxed Equivalence Verifier
              </p>
            </div>
          </div>

          <div className="h-6 w-px bg-slate-800 hidden sm:block" />

          {/* Vertex AI Status Pill */}
          <div
            className={`inline-flex items-center gap-1.5 rounded-full px-2.5 py-1 text-xs font-medium border transition-colors ${
              keyReady
                ? "bg-emerald-500/10 text-emerald-300 border-emerald-500/30"
                : "bg-rose-500/10 text-rose-300 border-rose-500/30"
            }`}
            title={
              keyReady
                ? `Vertex AI ready (${selectedModel || health?.model} · Thinking: ${thinkingLevel}) · ${runtimeLabel}`
                : health?.key_error || "Vertex AI credentials missing"
            }
          >
            <span
              className={`h-2 w-2 rounded-full ${
                keyReady ? "bg-emerald-400 animate-pulse" : "bg-rose-400"
              }`}
            />
            {keyReady ? (
              <KeyRound className="h-3.5 w-3.5 text-emerald-400" />
            ) : (
              <AlertTriangle className="h-3.5 w-3.5 text-rose-400" />
            )}
            <span className="max-w-[160px] truncate">
              {health === null
                ? "Checking..."
                : health?.status === "offline"
                ? "Backend Offline"
                : keyReady
                ? selectedModel || health?.model || "gemini-3.5-flash-lite"
                : "Missing Credentials"}
            </span>
            <button
              type="button"
              onClick={onRefreshHealth}
              disabled={healthChecking}
              className="ml-0.5 rounded-full p-0.5 text-current/70 hover:bg-white/10 hover:text-current transition cursor-pointer"
              title={`Probe live Vertex AI (${selectedModel})`}
            >
              <RefreshCw
                className={`h-3 w-3 ${healthChecking ? "animate-spin" : ""}`}
              />
            </button>
          </div>
        </div>

        {/* Right Side Controls */}
        <div className="flex flex-wrap items-center gap-2">
          {activeView === "workspace" && (
            <>
              {/* Model Selector */}
              <label
                className="flex items-center gap-1.5 rounded-lg border border-slate-700/80 bg-slate-950/70 px-2.5 py-1.5 text-xs text-slate-300"
                title="Switch Vertex AI model (default: low-cost Flash-Lite)"
              >
                <Cpu className="h-3.5 w-3.5 text-cyan-400" />
                <select
                  value={selectedModel}
                  onChange={(e) => onModelChange(e.target.value)}
                  disabled={isRunning}
                  aria-label="Vertex AI Model"
                  className="bg-transparent text-xs font-semibold text-slate-100 focus:outline-none cursor-pointer disabled:opacity-60"
                >
                  {modelOptions.map((m) => (
                    <option key={m.id} value={m.id} className="bg-slate-900 text-slate-100">
                      {m.label} ({m.badge})
                    </option>
                  ))}
                </select>
              </label>

              {/* Thinking Level (Low / Medium / High) */}
              <div
                className="inline-flex items-center rounded-lg border border-slate-700/80 bg-slate-950/70 p-0.5 text-[11px]"
                title="Thinking effort: Low (cheapest/default), Medium (balanced), High (deepest reasoning)"
              >
                <span className="inline-flex items-center gap-1 px-2 text-slate-400">
                  <Gauge className="h-3 w-3 text-amber-400" />
                </span>
                {THINKING_LEVELS.map((lvl) => {
                  const active = thinkingLevel === lvl.id;
                  return (
                    <button
                      key={lvl.id}
                      type="button"
                      disabled={isRunning}
                      onClick={() => onThinkingLevelChange(lvl.id)}
                      className={`rounded-md px-2 py-1 font-semibold transition cursor-pointer disabled:opacity-50 ${
                        active
                          ? lvl.id === "LOW"
                            ? "bg-emerald-500/20 text-emerald-300 border border-emerald-500/35"
                            : lvl.id === "MEDIUM"
                            ? "bg-cyan-500/20 text-cyan-200 border border-cyan-500/35"
                            : "bg-violet-500/20 text-violet-200 border border-violet-500/35"
                          : "text-slate-400 hover:text-slate-200 border border-transparent"
                      }`}
                    >
                      {lvl.label}
                    </button>
                  );
                })}
              </div>

              {/* Language */}
              <label className="flex items-center gap-1.5 rounded-lg border border-slate-700/80 bg-slate-950/70 px-2.5 py-1.5 text-xs text-slate-300">
                <Code2 className="h-3.5 w-3.5 text-slate-400" />
                <select
                  value={language}
                  onChange={(e) => onLanguageChange(e.target.value)}
                  disabled={isRunning}
                  className="bg-transparent text-xs font-semibold text-slate-100 focus:outline-none cursor-pointer disabled:opacity-60"
                >
                  {LANGUAGES.map((lang) => (
                    <option key={lang} value={lang} className="bg-slate-900 text-slate-100">
                      {lang}
                    </option>
                  ))}
                </select>
              </label>

              {/* Max Risk Slider + Save */}
              <div className="flex items-center gap-2 rounded-lg border border-slate-700/80 bg-slate-950/70 px-2.5 py-1.5">
                <div className="flex items-center gap-1 text-xs text-slate-400">
                  <SlidersHorizontal className="h-3.5 w-3.5 text-emerald-400" />
                  <span className="whitespace-nowrap">Risk</span>
                </div>
                <input
                  type="range"
                  min={10}
                  max={60}
                  step={1}
                  value={threshold}
                  disabled={isRunning}
                  onChange={(e) => onThresholdChange(Number(e.target.value))}
                  className="cj-slider w-16 sm:w-20 disabled:opacity-50"
                  aria-label="Max Allowed AI Risk Percentage"
                />
                <span className="w-8 text-right font-mono text-xs font-bold text-emerald-300">
                  {threshold}%
                </span>
                <button
                  type="button"
                  onClick={onSaveThreshold}
                  disabled={isRunning}
                  title={`Save ${threshold}% as default Max Risk`}
                  className={`inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-[11px] font-semibold transition cursor-pointer disabled:opacity-50 ${
                    riskJustSaved
                      ? "border-emerald-500/50 bg-emerald-500/20 text-emerald-200"
                      : hasUnsavedRisk
                      ? "border-amber-500/50 bg-amber-500/20 text-amber-200 hover:bg-amber-500/30"
                      : "border-slate-700 bg-slate-900 text-slate-300 hover:border-emerald-500/50 hover:text-white"
                  }`}
                >
                  {riskJustSaved ? (
                    <>
                      <Check className="h-3 w-3 text-emerald-300" />
                      <span>Saved</span>
                    </>
                  ) : (
                    <>
                      <Save className="h-3 w-3" />
                      <span>Save</span>
                    </>
                  )}
                </button>
              </div>

              {/* Rate-Limit Cooldown Pill */}
              {inCooldown && (
                <span className="inline-flex items-center gap-1 rounded-lg border border-amber-500/40 bg-amber-950/40 px-2 py-1.5 font-mono text-[11px] font-semibold text-amber-200">
                  <Timer className="h-3.5 w-3.5 text-amber-400" />
                  <span>Wait {cooldownSeconds}s</span>
                </span>
              )}

              <button
                type="button"
                onClick={onCheckCode}
                disabled={actionDisabled || !canRunCode}
                className="inline-flex items-center gap-1.5 rounded-lg border border-cyan-500/45 bg-cyan-500/15 px-3 py-2 text-xs font-semibold text-cyan-200 hover:bg-cyan-500/25 active:bg-cyan-500/30 disabled:cursor-not-allowed disabled:opacity-50 transition cursor-pointer"
              >
                {runningAction === "check" ? (
                  <Loader2 className="h-4 w-4 animate-spin text-cyan-300" />
                ) : (
                  <ScanSearch className="h-4 w-4 text-cyan-300" />
                )}
                <span>{runningAction === "check" ? "Analyzing..." : "Analyze Similarity"}</span>
              </button>

              <button
                type="button"
                onClick={onCancelRun}
                disabled={!isRunning}
                title={isRunning ? "Cancel current operation" : "Available while running"}
                className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-2 text-xs font-semibold transition ${
                  isRunning
                    ? "border-rose-500/60 bg-rose-600/25 text-rose-100 hover:bg-rose-600/40 cursor-pointer"
                    : "border-slate-800 bg-slate-900/70 text-slate-500 opacity-55 cursor-not-allowed"
                }`}
              >
                <XCircle className="h-4 w-4" />
                <span>Cancel</span>
              </button>

              <button
                type="button"
                onClick={onRegenerateCode}
                disabled={actionDisabled || !canRunCode}
                className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-600 px-3 py-2 text-xs font-semibold text-white shadow-lg shadow-emerald-500/20 hover:bg-emerald-500 active:bg-emerald-700 disabled:cursor-not-allowed disabled:opacity-50 transition cursor-pointer"
              >
                {runningAction === "regenerate" ? (
                  <Loader2 className="h-4 w-4 animate-spin" />
                ) : (
                  <Sparkles className="h-4 w-4" />
                )}
                <span>
                  {runningAction === "regenerate" ? "Refactoring..." : "Refactor & Verify"}
                </span>
              </button>

              <button
                type="button"
                onClick={onSolveFromQuestion}
                disabled={actionDisabled || !canSolveQuestion}
                title={
                  canSolveQuestion
                    ? "Synthesize and verify an idiomatic solution directly from the specification"
                    : "Paste or upload a Specification / Problem first"
                }
                className="inline-flex items-center gap-1.5 rounded-lg border border-violet-500/45 bg-violet-500/15 px-3 py-2 text-xs font-semibold text-violet-200 hover:bg-violet-500/25 disabled:cursor-not-allowed disabled:opacity-45 transition cursor-pointer"
              >
                {runningAction === "solve" ? (
                  <Loader2 className="h-4 w-4 animate-spin text-violet-300" />
                ) : (
                  <Wand2 className="h-4 w-4 text-violet-300" />
                )}
                <span>{runningAction === "solve" ? "Generating..." : "Solve Spec"}</span>
              </button>

              <button
                type="button"
                onClick={onOpenHistory}
                title="View your private 5-day saved code history"
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800/80 px-2.5 py-2 text-xs font-medium text-slate-200 hover:bg-slate-800 hover:text-emerald-300 transition cursor-pointer"
              >
                <History className="h-4 w-4 text-emerald-400" />
                <span>History</span>
                {historyCount > 0 && (
                  <span className="rounded-full bg-emerald-500/20 border border-emerald-500/35 px-1.5 py-0.2 font-mono text-[10px] font-bold text-emerald-300">
                    {historyCount}
                  </span>
                )}
              </button>
            </>
          )}

          {/* Signed-in User Chip */}
          {user && (
            <div className="inline-flex items-center gap-2 rounded-full border border-slate-700/80 bg-slate-950/80 pl-2.5 pr-2 py-1 text-xs">
              <span className="max-w-[130px] truncate font-mono text-[11px] text-slate-300">
                {localDevMode ? "Local Dev" : user.email}
              </span>
              <span
                className={`rounded px-1.5 py-0.5 text-[10px] font-semibold uppercase ${
                  isAdmin
                    ? "bg-cyan-500/15 text-cyan-300 border border-cyan-500/30"
                    : "bg-emerald-500/15 text-emerald-300 border border-emerald-500/30"
                }`}
              >
                {isAdmin ? "Admin" : `${user.used_today ?? 0}/${user.daily_limit ?? 25}`}
              </span>
              {!localDevMode && (
                <button
                  type="button"
                  onClick={onLogout}
                  title="Sign out & release team seat"
                  className="rounded-full p-1 text-slate-400 hover:bg-slate-800 hover:text-rose-300 transition cursor-pointer"
                >
                  <LogOut className="h-3.5 w-3.5" />
                </button>
              )}
            </div>
          )}
        </div>
      </div>

      {/* Live Pipeline Status Strip */}
      {(isRunning || pipelineStatus) && activeView === "workspace" && (
        <div className="mx-auto mt-2.5 flex max-w-[1800px] items-center justify-between gap-3 rounded-md border border-emerald-500/25 bg-emerald-950/25 px-3 py-1.5 text-xs text-emerald-200">
          <div className="flex items-center gap-2 min-w-0">
            {isRunning ? (
              <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-emerald-400" />
            ) : (
              <ShieldCheck className="h-3.5 w-3.5 shrink-0 text-emerald-400" />
            )}
            <span className="font-mono text-[11px] truncate">{pipelineStatus}</span>
          </div>
          {isRunning && (
            <button
              type="button"
              onClick={onCancelRun}
              className="inline-flex shrink-0 items-center gap-1 rounded border border-rose-500/50 bg-rose-500/20 px-2 py-0.5 text-[11px] font-semibold text-rose-200 hover:bg-rose-500/35 transition cursor-pointer"
            >
              <XCircle className="h-3 w-3" />
              <span>Stop</span>
            </button>
          )}
        </div>
      )}
    </header>
  );
}
