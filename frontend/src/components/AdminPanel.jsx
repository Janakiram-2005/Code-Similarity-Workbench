import React, { useState } from "react";
import {
  UserPlus,
  Users,
  Clock,
  Activity,
  Check,
  X,
  PauseCircle,
  PlayCircle,
  Trash2,
  Shield,
  RefreshCw,
  HardDrive,
  Lock,
  KeyRound,
  LogOut,
  ArrowLeft,
  AlertCircle,
  Radio,
} from "lucide-react";

export default function AdminPanel({
  adminUnlocked,
  adminEmail,
  adminPasscodeConfigured,
  passcodeBusy,
  passcodeError,
  onAdminLogin,
  onAdminLogout,
  onBackToRewriter,
  adminState,
  loading,
  onRefresh,
  onAddFriend,
  onToggleStatus,
  onUpdateLimit,
  onRemoveFriend,
  onDismissRequest,
  onReleaseTeamSession,
}) {
  const [passcode, setPasscode] = useState("");
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [dailyLimit, setDailyLimit] = useState(25);
  const [busyEmail, setBusyEmail] = useState("");
  const [releasingSession, setReleasingSession] = useState(false);

  const handlePasscodeSubmit = async (e) => {
    e.preventDefault();
    if (!passcode.trim() || passcodeBusy) return;
    const ok = await onAdminLogin(passcode);
    if (ok) {
      setPasscode("");
    }
  };

  if (!adminUnlocked) {
    return (
      <div className="mx-auto max-w-md py-8">
        <div className="rounded-2xl border border-slate-800 bg-slate-900/85 p-6 shadow-2xl space-y-5">
          <div className="flex items-center justify-between gap-3">
            <div className="flex items-center gap-3">
              <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-cyan-500/15 border border-cyan-500/30 text-cyan-300">
                <Lock className="h-5 w-5" />
              </div>
              <div>
                <h2 className="text-base font-bold text-white">
                  Admin Passcode Login
                </h2>
                <p className="text-[11px] text-slate-400">
                  Signed in as <span className="font-mono text-slate-200">{adminEmail}</span>
                </p>
              </div>
            </div>
            <button
              type="button"
              onClick={onBackToRewriter}
              className="inline-flex items-center gap-1 rounded-lg border border-slate-700 bg-slate-800 px-2.5 py-1.5 text-xs text-slate-200 hover:bg-slate-700 transition cursor-pointer"
            >
              <ArrowLeft className="h-3.5 w-3.5" />
              <span>Workspace</span>
            </button>
          </div>

          <div className="rounded-xl border border-slate-800 bg-slate-950/70 p-3.5 text-xs text-slate-400 leading-relaxed">
            Option-B Two-Step Security: Your Google account matches <code className="font-mono text-slate-200">ADMIN_EMAIL</code>. Enter <code className="font-mono text-slate-200">ADMIN_PASSCODE</code> from <code className="font-mono text-slate-200">.env</code> to manage allowlisted users and release workspace locks.
          </div>

          {!adminPasscodeConfigured && (
            <div className="flex items-start gap-2 rounded-xl border border-amber-500/35 bg-amber-950/25 p-3 text-xs text-amber-200">
              <AlertCircle className="h-4 w-4 shrink-0 text-amber-400 mt-0.5" />
              <span>
                <code className="font-mono">ADMIN_PASSCODE</code> is not set in backend <code className="font-mono">.env</code> / Cloud Run env. Configure it before signing in.
              </span>
            </div>
          )}

          {passcodeError && (
            <div className="flex items-start gap-2 rounded-xl border border-rose-500/40 bg-rose-950/40 p-3 text-xs text-rose-200">
              <AlertCircle className="h-4 w-4 shrink-0 text-rose-400 mt-0.5" />
              <span>{passcodeError}</span>
            </div>
          )}

          <form onSubmit={handlePasscodeSubmit} className="space-y-3">
            <div className="space-y-1.5">
              <label className="text-xs font-medium text-slate-300">
                Admin Passcode
              </label>
              <div className="relative">
                <KeyRound className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-slate-500" />
                <input
                  type="password"
                  required
                  value={passcode}
                  onChange={(e) => setPasscode(e.target.value)}
                  placeholder="Enter ADMIN_PASSCODE from .env"
                  autoFocus
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 pl-9 pr-3 py-2 text-xs text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                />
              </div>
            </div>

            <button
              type="submit"
              disabled={passcodeBusy || !passcode.trim()}
              className="w-full inline-flex items-center justify-center gap-2 rounded-lg bg-emerald-600 px-4 py-2.5 text-xs font-semibold text-white hover:bg-emerald-500 disabled:opacity-50 transition cursor-pointer"
            >
              <Shield className="h-4 w-4" />
              <span>{passcodeBusy ? "Verifying Passcode..." : "Admin Sign In"}</span>
            </button>
          </form>
        </div>
      </div>
    );
  }

  const friends = adminState?.friends || [];
  const pending = adminState?.pending_requests || [];
  const teamSession = adminState?.team_session || { active: false };
  const stats = adminState?.stats || {
    total_friends: 0,
    active_friends: 0,
    pending_count: 0,
    runs_today: 0,
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (!email.trim()) return;
    setBusyEmail("add");
    const ok = await onAddFriend({
      email: email.trim(),
      name: name.trim(),
      daily_limit: Number(dailyLimit) || 25,
    });
    setBusyEmail("");
    if (ok) {
      setEmail("");
      setName("");
    }
  };

  const handleQuickApprove = async (req) => {
    setBusyEmail(req.email);
    await onAddFriend({
      email: req.email,
      name: req.name || "",
      daily_limit: 25,
    });
    setBusyEmail("");
  };

  const handleForceRelease = async () => {
    setReleasingSession(true);
    await onReleaseTeamSession();
    setReleasingSession(false);
  };

  return (
    <div className="space-y-4">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-slate-900/75 p-4">
        <div className="space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <Shield className="h-5 w-5 text-emerald-400" />
            <h2 className="text-base font-bold text-white">
              Admin Access &amp; Team Session Manager
            </h2>
            <span className="inline-flex items-center gap-1 rounded-full border border-emerald-500/35 bg-emerald-500/15 px-2.5 py-0.5 text-[10px] font-semibold text-emerald-300">
              Passcode Unlocked
            </span>
            <span className="inline-flex items-center gap-1 rounded-full border border-slate-700 bg-slate-950 px-2.5 py-0.5 text-[11px] text-slate-300">
              <HardDrive className="h-3 w-3 text-cyan-400" />
              {adminState?.storage_mode === "gcs"
                ? "Cloud Storage Allowlist"
                : "Local JSON Allowlist"}
            </span>
          </div>
          <p className="text-xs text-slate-400">
            Admin: <span className="font-mono text-slate-200">{adminState?.admin_email || adminEmail}</span> · Manage approved Gmail users, daily limits, and single team lock.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={onBackToRewriter}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-700 transition cursor-pointer"
          >
            <ArrowLeft className="h-3.5 w-3.5" />
            <span>Workspace</span>
          </button>
          <button
            type="button"
            onClick={onRefresh}
            disabled={loading}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-700 transition cursor-pointer"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
            <span>Refresh</span>
          </button>
          <button
            type="button"
            onClick={onAdminLogout}
            className="inline-flex items-center gap-1.5 rounded-lg border border-rose-500/40 bg-rose-500/15 px-3 py-1.5 text-xs font-medium text-rose-200 hover:bg-rose-500/25 transition cursor-pointer"
            title="Lock /admin passcode session"
          >
            <LogOut className="h-3.5 w-3.5" />
            <span>Lock Admin</span>
          </button>
        </div>
      </div>

      {/* Single Active Team Session Banner */}
      <div
        className={`flex flex-wrap items-center justify-between gap-3 rounded-xl border p-4 ${
          teamSession.active
            ? "border-cyan-500/40 bg-cyan-950/20"
            : "border-slate-800 bg-slate-900/70"
        }`}
      >
        <div className="space-y-1">
          <div className="flex items-center gap-2 text-xs font-semibold">
            <Radio
              className={`h-4 w-4 ${
                teamSession.active ? "text-cyan-400 animate-pulse" : "text-slate-500"
              }`}
            />
            <span className={teamSession.active ? "text-cyan-200" : "text-slate-300"}>
              {teamSession.active
                ? "Single Team Session Active"
                : "Single Team Session Idle"}
            </span>
          </div>
          {teamSession.active ? (
            <p className="text-xs text-slate-300">
              Occupied by{" "}
              <span className="font-mono font-semibold text-cyan-200">
                {teamSession.email}
              </span>{" "}
              · Auto-expires in{" "}
              <span className="font-mono text-amber-300">
                {Math.max(1, Math.ceil((teamSession.remaining_seconds || 0) / 60))}m
              </span>{" "}
              if idle. Other member emails are blocked until released (Admin remains unaffected).
            </p>
          ) : (
            <p className="text-xs text-slate-400">
              No member currently holds the workspace seat. The next approved user can sign in (auto-releases after{" "}
              {adminState?.team_session_timeout_minutes || 20}m inactivity).
            </p>
          )}
        </div>

        {teamSession.active && (
          <button
            type="button"
            onClick={handleForceRelease}
            disabled={releasingSession}
            className="inline-flex items-center gap-1.5 rounded-lg border border-rose-500/45 bg-rose-600/20 px-3 py-1.5 text-xs font-semibold text-rose-200 hover:bg-rose-600/35 disabled:opacity-50 transition cursor-pointer"
          >
            <LogOut className="h-3.5 w-3.5" />
            <span>{releasingSession ? "Releasing..." : "Force End Team Session"}</span>
          </button>
        )}
      </div>

      {/* Stat Cards */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-3.5">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>Total Users</span>
            <Users className="h-4 w-4 text-cyan-400" />
          </div>
          <p className="mt-1 font-mono text-2xl font-bold text-white">
            {stats.total_friends}
          </p>
        </div>
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-3.5">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>Active Access</span>
            <PlayCircle className="h-4 w-4 text-emerald-400" />
          </div>
          <p className="mt-1 font-mono text-2xl font-bold text-emerald-300">
            {stats.active_friends}
          </p>
        </div>
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-3.5">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>Pending Requests</span>
            <Clock className="h-4 w-4 text-amber-400" />
          </div>
          <p className="mt-1 font-mono text-2xl font-bold text-amber-300">
            {stats.pending_count}
          </p>
        </div>
        <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-3.5">
          <div className="flex items-center justify-between text-xs text-slate-400">
            <span>Member Runs Today</span>
            <Activity className="h-4 w-4 text-violet-400" />
          </div>
          <p className="mt-1 font-mono text-2xl font-bold text-violet-300">
            {stats.runs_today}
          </p>
        </div>
      </div>

      {/* Grant Access Form */}
      <form
        onSubmit={handleSubmit}
        className="rounded-xl border border-slate-800 bg-slate-900/75 p-4 space-y-3"
      >
        <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-slate-200">
          <UserPlus className="h-4 w-4 text-emerald-400" />
          <span>Add Approved Email</span>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-4 gap-2.5">
          <input
            type="email"
            required
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            placeholder="user@example.com"
            className="md:col-span-2 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
          />
          <input
            type="text"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="Display Name (optional)"
            className="rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
          />
          <div className="flex gap-2">
            <input
              type="number"
              min={1}
              max={1000}
              value={dailyLimit}
              onChange={(e) => setDailyLimit(e.target.value)}
              title="Daily API run limit"
              className="w-24 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-xs text-slate-100 focus:border-emerald-500 focus:outline-none"
            />
            <button
              type="submit"
              disabled={busyEmail === "add"}
              className="flex-1 inline-flex items-center justify-center gap-1.5 rounded-lg bg-emerald-600 px-3 py-2 text-xs font-semibold text-white hover:bg-emerald-500 disabled:opacity-50 transition cursor-pointer"
            >
              <UserPlus className="h-3.5 w-3.5" />
              <span>Grant</span>
            </button>
          </div>
        </div>
      </form>

      {/* Pending Requests Queue */}
      {pending.length > 0 && (
        <div className="rounded-xl border border-amber-500/35 bg-amber-950/15 p-4 space-y-3">
          <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-amber-200">
            <Clock className="h-4 w-4 text-amber-400" />
            <span>Pending Access Requests ({pending.length})</span>
          </div>
          <div className="space-y-2">
            {pending.map((req) => (
              <div
                key={req.email}
                className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-800 bg-slate-900/90 px-3.5 py-2.5"
              >
                <div className="space-y-0.5">
                  <div className="flex items-center gap-2">
                    <span className="text-xs font-semibold text-white">
                      {req.name}
                    </span>
                    <span className="font-mono text-xs text-amber-300">
                      {req.email}
                    </span>
                  </div>
                  {req.note && (
                    <p className="text-[11px] text-slate-400">
                      &ldquo;{req.note}&rdquo;
                    </p>
                  )}
                </div>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    disabled={busyEmail === req.email}
                    onClick={() => handleQuickApprove(req)}
                    className="inline-flex items-center gap-1 rounded-md bg-emerald-600 px-2.5 py-1 text-[11px] font-semibold text-white hover:bg-emerald-500 transition cursor-pointer"
                  >
                    <Check className="h-3.5 w-3.5" />
                    <span>Approve</span>
                  </button>
                  <button
                    type="button"
                    onClick={() => onDismissRequest(req.email)}
                    className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-800 px-2.5 py-1 text-[11px] text-slate-300 hover:text-rose-300 transition cursor-pointer"
                  >
                    <X className="h-3.5 w-3.5" />
                    <span>Dismiss</span>
                  </button>
                </div>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Approved Users Table */}
      <div className="rounded-xl border border-slate-800 bg-slate-900/75 overflow-hidden">
        <div className="border-b border-slate-800 px-4 py-3 flex items-center justify-between">
          <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-200">
            Allowed Users ({friends.length})
          </h3>
        </div>

        {friends.length === 0 ? (
          <div className="p-6 text-center text-xs text-slate-400">
            No users added yet. Enter a user&apos;s Google email address above to
            grant access.
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-slate-800 bg-slate-950/60 text-[11px] uppercase text-slate-400">
                <tr>
                  <th className="px-4 py-2.5">User</th>
                  <th className="px-4 py-2.5">Status</th>
                  <th className="px-4 py-2.5">Today / Limit</th>
                  <th className="px-4 py-2.5">Total Runs</th>
                  <th className="px-4 py-2.5 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/80">
                {friends.map((friend) => {
                  const isActive = friend.status === "active";
                  return (
                    <tr key={friend.email} className="hover:bg-slate-800/30">
                      <td className="px-4 py-3">
                        <div className="font-semibold text-slate-100">
                          {friend.name}
                        </div>
                        <div className="font-mono text-[11px] text-slate-400">
                          {friend.email}
                        </div>
                      </td>
                      <td className="px-4 py-3">
                        <span
                          className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[11px] font-semibold ${
                            isActive
                              ? "border-emerald-500/35 bg-emerald-500/15 text-emerald-300"
                              : "border-amber-500/35 bg-amber-500/15 text-amber-300"
                          }`}
                        >
                          {isActive ? "Active" : "Paused"}
                        </span>
                      </td>
                      <td className="px-4 py-3 font-mono text-slate-200">
                        <span>
                          {friend.used_today} / {friend.daily_limit}
                        </span>
                        <button
                          type="button"
                          onClick={() =>
                            onUpdateLimit(friend.email, friend.daily_limit + 10)
                          }
                          className="ml-2 rounded border border-slate-700 bg-slate-950 px-1.5 py-0.5 text-[10px] text-slate-300 hover:border-emerald-500/50 cursor-pointer"
                          title="Increase daily limit by +10"
                        >
                          +10
                        </button>
                      </td>
                      <td className="px-4 py-3 font-mono text-slate-400">
                        {friend.total_runs}
                      </td>
                      <td className="px-4 py-3 text-right">
                        <div className="inline-flex items-center gap-1.5">
                          <button
                            type="button"
                            onClick={() =>
                              onToggleStatus(
                                friend.email,
                                isActive ? "paused" : "active"
                              )
                            }
                            className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-900 px-2 py-1 text-[11px] text-slate-200 hover:border-slate-500 transition cursor-pointer"
                          >
                            {isActive ? (
                              <>
                                <PauseCircle className="h-3.5 w-3.5 text-amber-400" />
                                <span>Pause</span>
                              </>
                            ) : (
                              <>
                                <PlayCircle className="h-3.5 w-3.5 text-emerald-400" />
                                <span>Enable</span>
                              </>
                            )}
                          </button>
                          <button
                            type="button"
                            onClick={() => onRemoveFriend(friend.email)}
                            className="inline-flex items-center gap-1 rounded-md border border-slate-800 bg-slate-900 px-2 py-1 text-[11px] text-slate-400 hover:border-rose-500/40 hover:text-rose-300 transition cursor-pointer"
                            title="Remove access"
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                          </button>
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
