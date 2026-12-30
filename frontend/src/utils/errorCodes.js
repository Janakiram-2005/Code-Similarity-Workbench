/**
 * Structured API error mapping for CodeRefactor AI.
 */

export class ApiError extends Error {
  constructor(code, message, status = 500, details = null) {
    super(message);
    this.name = "ApiError";
    this.code = code || "UNKNOWN_ERROR";
    this.status = status;
    this.details = details;
    this.retryAfter = details?.retry_after || null;
  }
}

const CODE_HINTS = {
  UNAUTHORIZED: "Your session timed out, was ended by Admin, or you are not signed in. Please sign in with Google.",
  AUTH_NOT_CONFIGURED: "GOOGLE_CLIENT_ID is not configured on this server.",
  AUTH_ERROR: "Google Sign-In verification failed. Please sign in again.",
  ACCESS_DENIED: "Your Google account is not approved on the allowlist or is currently paused by the admin.",
  TEAM_SESSION_ACTIVE: "Only one team workspace session can run at a time. Wait for them to Sign Out, inactivity timeout, or ask the Admin to release it.",
  ADMIN_FORBIDDEN: "Only the configured Admin Google account can access /admin.",
  ADMIN_PASSCODE_REQUIRED: "Enter the ADMIN_PASSCODE from backend/.env to unlock Admin access.",
  ADMIN_INVALID_PASSCODE: "Incorrect Admin passcode. Double-check ADMIN_PASSCODE in backend/.env.",
  ADMIN_PASSCODE_NOT_CONFIGURED: "Set ADMIN_PASSCODE in backend/.env or Cloud Run environment variables.",
  ADMIN_RATE_LIMITED: "Too many failed Admin passcode attempts. Wait before trying again.",
  RATE_LIMITED: "Cooldown active to prevent accidental duplicate Vertex AI billing. Wait a few seconds before retrying.",
  QUOTA_EXCEEDED: "Daily usage limit reached. Ask the admin to increase your daily quota.",
  INVALID_REQUEST: "Please verify your code, model, threshold, or question input.",
  INVALID_ATTACHMENT: "Check your uploaded file format (.txt, .md, .pdf, .png, .jpg, .webp) and 10 MB max size.",
  PAYLOAD_TOO_LARGE: "Payload exceeded the 16 MB request limit.",
  MISSING_VERTEX_KEY: "Vertex AI credentials are missing on the backend.",
  VERTEX_AUTH_ERROR: "Vertex AI rejected credentials or lacks the 'Vertex AI User' IAM role.",
  VERTEX_QUOTA_ERROR: "Vertex AI rate limit hit. Wait a few seconds and retry.",
  VERTEX_MODEL_ERROR: "Selected Vertex AI model or location is unavailable.",
  VERTEX_TRUNCATED: "Model output hit the token limit before finishing. Try Retry Better or raise Thinking Level.",
  VERTEX_SAFETY_BLOCKED: "Generation stopped by Vertex AI safety/recitation filters.",
  VERTEX_ERROR: "Upstream Vertex AI call failed. Please try again.",
  STORE_ERROR: "Failed to read or write persistent storage (allowlist/history).",
  BACKEND_OFFLINE: "Backend server unreachable.",
  INTERNAL_ERROR: "Unexpected server error occurred.",
};

export function normalizeApiError(err, fallbackStatus = 500) {
  if (err instanceof ApiError) {
    return {
      code: err.code,
      status: err.status,
      message: err.message || CODE_HINTS[err.code] || "Request failed.",
      hint: CODE_HINTS[err.code] || "",
      retryAfter: err.retryAfter || null,
    };
  }
  const code = err?.code || (fallbackStatus >= 500 ? "BACKEND_OFFLINE" : "UNKNOWN_ERROR");
  return {
    code,
    status: fallbackStatus,
    message: err?.message || CODE_HINTS[code] || "Request failed.",
    hint: CODE_HINTS[code] || "",
    retryAfter: err?.retryAfter || null,
  };
}

export async function parseJsonErrorResponse(response) {
  const rawText = await response.text().catch(() => "");
  let data = {};
  try {
    data = rawText ? JSON.parse(rawText) : {};
  } catch {
    data = {};
  }
  const code =
    data.code ||
    (response.status === 401
      ? "UNAUTHORIZED"
      : response.status === 403
      ? "ACCESS_DENIED"
      : response.status === 423
      ? "TEAM_SESSION_ACTIVE"
      : response.status === 413
      ? "PAYLOAD_TOO_LARGE"
      : response.status === 429
      ? "RATE_LIMITED"
      : response.status >= 500 && !data.error
      ? "BACKEND_OFFLINE"
      : "UNKNOWN_ERROR");

  const msg = data.error || CODE_HINTS[code] || `Request failed (${response.status})`;
  return new ApiError(code, msg, response.status, data);
}
