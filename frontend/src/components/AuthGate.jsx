import React, { useEffect, useRef, useState } from "react";
import {
  ShieldCheck,
  Lock,
  MailCheck,
  Send,
  AlertCircle,
  Loader2,
  LogOut,
  Users,
  RefreshCw,
} from "lucide-react";

export default function AuthGate({
  googleClientId,
  authError,
  deniedInfo,
  teamConflict,
  onGoogleCredential,
  onRequestAccess,
  onResetDenied,
  onResetConflict,
  requestingAccess,
  requestSentMsg,
}) {
  const buttonHostRef = useRef(null);
  const [note, setNote] = useState("");
  const [gsiReady, setGsiReady] = useState(false);

  useEffect(() => {
    if (!googleClientId) return;

    const initButton = () => {
      if (!window.google?.accounts?.id || !buttonHostRef.current) return;
      window.google.accounts.id.initialize({
        client_id: googleClientId,
        callback: (response) => {
          if (response?.credential) {
            onGoogleCredential(response.credential);
          }
        },
      });
      buttonHostRef.current.innerHTML = "";
      window.google.accounts.id.renderButton(buttonHostRef.current, {
        theme: "filled_black",
        size: "large",
        shape: "pill",
        width: 280,
        text: "continue_with",
      });
      setGsiReady(true);
    };

    if (window.google?.accounts?.id) {
      initButton();
      return;
    }

    const existing = document.querySelector('script[data-gsi="1"]');
    if (existing) {
      existing.addEventListener("load", initButton);
      return () => existing.removeEventListener("load", initButton);
    }

    const script = document.createElement("script");
    script.src = "https://accounts.google.com/gsi/client";
    script.async = true;
    script.defer = true;
    script.dataset.gsi = "1";
    script.onload = initButton;
    document.head.appendChild(script);
  }, [googleClientId, onGoogleCredential, deniedInfo, teamConflict]);

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100 flex items-center justify-center p-4">
      <div className="w-full max-w-md rounded-2xl border border-slate-800 bg-slate-900/85 p-6 shadow-2xl space-y-5">
        <div className="flex items-center gap-3">
          <div className="flex h-11 w-11 items-center justify-center rounded-xl bg-emerald-500/15 border border-emerald-500/30 text-emerald-400">
            <ShieldCheck className="h-6 w-6" />
          </div>
          <div>
            <h1 className="text-lg font-bold tracking-tight text-white">
              CodeRefactor AI
            </h1>
            <p className="text-xs text-slate-400">
              Code Similarity Analysis, Idiomatic Refactoring &amp; Verification
            </p>
          </div>
        </div>

        <div className="rounded-xl border border-slate-800 bg-slate-950/70 p-4 space-y-2 text-xs text-slate-300">
          <div className="flex items-center gap-2 font-semibold text-slate-200">
            <Lock className="h-3.5 w-3.5 text-emerald-400" />
            <span>Invite-Only Google Access · Single Workspace Seat</span>
          </div>
          <p className="text-slate-400 leading-relaxed">
            Sign in with your approved Google account to analyze code similarity patterns,
            refactor implementations into compact idioms, or synthesize solutions from specifications.
            Only one non-admin team session runs at a time; Admin can always sign in.
          </p>
        </div>

        {authError && (
          <div className="flex items-start gap-2 rounded-xl border border-rose-500/40 bg-rose-950/40 p-3 text-xs text-rose-200">
            <AlertCircle className="h-4 w-4 shrink-0 text-rose-400 mt-0.5" />
            <span>{authError}</span>
          </div>
        )}

        {requestSentMsg && (
          <div className="flex items-start gap-2 rounded-xl border border-emerald-500/40 bg-emerald-950/35 p-3 text-xs text-emerald-200">
            <MailCheck className="h-4 w-4 shrink-0 text-emerald-400 mt-0.5" />
            <span>{requestSentMsg}</span>
          </div>
        )}

        {teamConflict && (
          <div className="space-y-3 rounded-xl border border-cyan-500/35 bg-cyan-950/20 p-4 text-xs">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2 font-semibold text-cyan-200">
                <Users className="h-4 w-4 text-cyan-400" />
                <span>Team Session Currently Active</span>
              </div>
              <span className="rounded bg-cyan-500/20 border border-cyan-500/35 px-1.5 py-0.5 font-mono text-[10px] font-bold text-cyan-200">
                TEAM_SESSION_ACTIVE
              </span>
            </div>
            <p className="text-slate-300 leading-relaxed">
              Active user:{" "}
              <span className="font-mono text-cyan-200">
                {teamConflict.active_email || "team member"}
              </span>
              {teamConflict.remaining_seconds
                ? ` (~${Math.max(1, Math.ceil(teamConflict.remaining_seconds / 60))}m idle timeout left)`
                : ""}
              . Ask them to click Sign Out when done, or ask Admin to release the seat on{" "}
              <code className="font-mono text-slate-200">/admin</code>.
            </p>
            <button
              type="button"
              onClick={onResetConflict}
              className="w-full inline-flex items-center justify-center gap-1.5 rounded-lg border border-cyan-500/40 bg-slate-900 px-3 py-2 text-xs font-medium text-cyan-200 hover:bg-slate-800 transition cursor-pointer"
            >
              <RefreshCw className="h-3.5 w-3.5" />
              <span>Try Sign-In Again (or Sign in as Admin below)</span>
            </button>
          </div>
        )}

        {deniedInfo ? (
          <div className="space-y-3 rounded-xl border border-amber-500/30 bg-amber-950/20 p-4">
            <div className="text-xs text-amber-200 space-y-1">
              <p className="font-semibold">
                Account signed in: <span className="font-mono">{deniedInfo.email}</span>
              </p>
              <p className="text-amber-300/80">
                {deniedInfo.access_status === "pending"
                  ? "Your access request is already waiting for admin approval."
                  : deniedInfo.access_status === "paused"
                  ? "Your access is currently paused by the admin."
                  : "This email is not on the approved access allowlist yet."}
              </p>
            </div>

            {deniedInfo.can_request_access && !requestSentMsg && (
              <div className="space-y-2">
                <input
                  type="text"
                  value={note}
                  onChange={(e) => setNote(e.target.value)}
                  placeholder="Optional note (e.g. Hey, it's Rahul!)"
                  className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-200 placeholder:text-slate-500 focus:border-emerald-500 focus:outline-none"
                />
                <button
                  type="button"
                  onClick={() => onRequestAccess(deniedInfo.id_token, note)}
                  disabled={requestingAccess}
                  className="w-full inline-flex items-center justify-center gap-2 rounded-lg bg-emerald-600 px-4 py-2 text-xs font-semibold text-white hover:bg-emerald-500 disabled:opacity-50 transition cursor-pointer"
                >
                  {requestingAccess ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    <Send className="h-4 w-4" />
                  )}
                  <span>Request Admin Approval</span>
                </button>
              </div>
            )}

            <button
              type="button"
              onClick={onResetDenied}
              className="w-full inline-flex items-center justify-center gap-1.5 rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-xs font-medium text-slate-300 hover:text-white transition cursor-pointer"
            >
              <LogOut className="h-3.5 w-3.5" />
              <span>Try a Different Google Account</span>
            </button>
          </div>
        ) : !googleClientId ? (
          <div className="rounded-xl border border-amber-500/35 bg-amber-950/25 p-4 text-xs text-amber-200 space-y-1.5">
            <p className="font-semibold">Google OAuth Client Not Configured</p>
            <p className="text-amber-300/80 leading-relaxed">
              Set <code className="font-mono">GOOGLE_CLIENT_ID</code> in your
              environment variables to enable Google Sign-In.
            </p>
          </div>
        ) : (
          <div className="flex flex-col items-center gap-2 py-2">
            <div ref={buttonHostRef} className="min-h-[42px]" />
            {!gsiReady && (
              <span className="inline-flex items-center gap-1.5 text-xs text-slate-400">
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
                Loading Google Sign-In...
              </span>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
