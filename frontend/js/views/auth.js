import { ApiError, api, resetCsrf } from "../api.js";
import { field, h } from "../dom.js";
import { session } from "../session.js";

const MIN_PASSWORD = 12;

// `title` names the browser tab; `sub` is optional (the sign-in card has none).
const COPY = {
  signin: { title: "Sign in", heading: "Sign in", sub: "", cta: "Sign in", busy: "Signing in…" },
  signup: {
    title: "Sign up",
    heading: "Create account",
    sub: "",
    cta: "Create account",
    busy: "Creating account…",
  },
  reset: {
    title: "Reset password",
    heading: "Forgot it?",
    sub: "We will email you a link to set a new password.",
    cta: "Send reset link",
    busy: "Sending…",
  },
  resetConfirm: {
    title: "Reset password",
    heading: "Choose a new password",
    sub: "Signing in again is required on all your devices afterwards.",
    cta: "Save new password",
    busy: "Saving…",
  },
};

/** Translate field-level validation errors without echoing what the user typed. */
function fieldMessages(error) {
  const messages = {};
  for (const detail of error.details || []) {
    const name = detail.location?.[detail.location.length - 1];
    if (name === "email") messages.email = "Enter a valid email address.";
    if (name === "password") {
      messages.password = detail.type === "string_too_long"
        ? "Use at most 128 characters."
        : `Use at least ${MIN_PASSWORD} characters.`;
    }
  }
  return messages;
}

export function renderAuth({ main, mode, query, navigate, onSignedIn }) {
  const copy = COPY[mode];
  // Keep the reset token in memory only, and remove it from the address bar and history.
  const resetToken = mode === "resetConfirm" ? query.get("token") : null;
  if (resetToken) history.replaceState(null, "", "#/reset/confirm");

  const formError = h("p", { class: "form-error", role: "alert", hidden: true });
  const notice = h("p", { class: "form-notice", role: "status", hidden: true });
  const submit = h("button", { type: "submit", class: "btn btn-primary btn-block" }, copy.cta);

  const email = field({
    id: "auth-email",
    label: "Email",
    input: h("input", { type: "email", name: "email", required: true, placeholder: "you@example.com" }),
  });
  const password = field({
    id: "auth-password",
    label: mode === "resetConfirm" ? "New password" : "Password",
    hint: mode === "signin" ? null : `At least ${MIN_PASSWORD} characters.`,
    after: mode === "signin" ? h("a", { href: "#/reset", class: "forgot-link" }, "Forgot password?") : null,
    input: h("input", {
      type: "password",
      name: "password",
      required: true,
      minlength: mode === "signin" ? 1 : MIN_PASSWORD,
      maxlength: 128,
    }),
  });
  // New passwords: live length feedback (orange while too short, green once long enough).
  if (mode === "signup" || mode === "resetConfirm") {
    const hint = password.element.querySelector(".field-hint");
    password.input.addEventListener("input", () => {
      const length = password.input.value.length;
      const short = length > 0 && length < MIN_PASSWORD;
      password.input.classList.toggle("is-short", short);
      hint.classList.toggle("is-short", short);
      hint.classList.toggle("is-ok", length >= MIN_PASSWORD);
      const missing = MIN_PASSWORD - length;
      hint.textContent = !length
        ? `At least ${MIN_PASSWORD} characters.`
        : short
          ? `${missing} more character${missing === 1 ? "" : "s"} needed (${length} of ${MIN_PASSWORD}).`
          : `✓ At least ${MIN_PASSWORD} characters.`;
      if (!short) password.setError("");
    });
  }

  const confirm = field({
    id: "auth-confirm",
    label: "Repeat new password",
    input: h("input", { type: "password", name: "confirm", required: true, maxlength: 128 }),
  });

  const fields = {
    signin: [email, password],
    signup: [email, password],
    reset: [email],
    resetConfirm: [password, confirm],
  }[mode];

  const switcher = {
    signin: ["New to Archivo?", "Create account", "#/register"],
    signup: ["Have an account?", "Sign in", "#/login"],
    reset: ["Remembered it?", "Sign in", "#/login"],
    resetConfirm: ["Need a new link?", "Request one", "#/reset"],
  }[mode];

  function showError(message) {
    formError.textContent = message;
    formError.hidden = !message;
  }

  function setBusy(busy) {
    submit.disabled = busy;
    submit.textContent = busy ? copy.busy : copy.cta;
    for (const item of fields) item.input.disabled = busy;
  }

  async function signIn() {
    await api("/auth/login", {
      method: "POST",
      workspace: false,
      authRedirect: false,
      body: { email: email.input.value.trim(), password: password.input.value },
    });
    resetCsrf(); // Login replaces the session the CSRF token was bound to.
    await onSignedIn();
  }

  async function handle(event) {
    event.preventDefault();
    showError("");
    for (const item of fields) item.setError("");
    if (mode === "resetConfirm" && password.input.value !== confirm.input.value) {
      confirm.setError("The passwords don't match.");
      confirm.input.focus();
      return;
    }
    if (mode !== "signin" && mode !== "reset" && password.input.value.length < MIN_PASSWORD) {
      password.setError(`Use at least ${MIN_PASSWORD} characters.`);
      password.input.focus();
      return;
    }
    setBusy(true);
    try {
      if (mode === "signin") {
        await signIn();
        return;
      }
      if (mode === "signup") {
        await api("/auth/register", {
          method: "POST",
          workspace: false,
          authRedirect: false,
          body: { email: email.input.value.trim(), password: password.input.value },
        });
        navigate("#/login?registered=1");
        return;
      }
      if (mode === "reset") {
        await api("/auth/password-reset", {
          method: "POST",
          workspace: false,
          authRedirect: false,
          body: { email: email.input.value.trim() },
        });
        form.replaceChildren(
          heading(),
          h(
            "p",
            { class: "form-notice", role: "status" },
            "If an account exists for that email, a reset link is on its way. It expires in 30 minutes.",
          ),
          h("a", { href: "#/login", class: "btn btn-outline btn-block" }, "Back to sign in"),
        );
        return;
      }
      await api("/auth/password-reset/confirm", {
        method: "POST",
        workspace: false,
        authRedirect: false,
        body: { token: resetToken || "", password: password.input.value },
      });
      resetCsrf();
      navigate("#/login?reset=done");
    } catch (error) {
      if (!(error instanceof ApiError)) throw error;
      const messages = fieldMessages(error);
      if (Object.keys(messages).length) {
        if (messages.email) email.setError(messages.email);
        if (messages.password) password.setError(messages.password);
        if (mode === "resetConfirm" && error.details.some((d) => d.location?.includes("token"))) {
          showError("This reset link is incomplete. Request a new one.");
        }
      } else if (mode === "signin" && error.status === 401) {
        showError("Incorrect email or password.");
      } else if (error.code === "registration_closed") {
        showError(
          "The demo is full right now. Temporary accounts are deleted automatically after a short time, so try again in a little while.",
        );
      } else if (mode === "signup" && error.status === 409) {
        showError("An account with this email already exists. Sign in instead.");
      } else if (error.code === "invalid_reset_token") {
        showError("This reset link is invalid, already used, or expired. Request a new one.");
      } else if (mode === "reset" && error.status === 503) {
        showError("Password reset email isn't configured on this server. Ask its administrator.");
      } else {
        showError(error.friendly);
      }
      setBusy(false);
    }
  }

  function heading() {
    return h(
      "div",
      { class: "auth-heading" },
      h("h2", { class: "auth-card-title", tabindex: "-1" }, copy.heading),
      copy.sub ? h("p", { class: "muted" }, copy.sub) : null,
    );
  }

  const form = h(
    "form",
    { class: "auth-card", novalidate: true, onSubmit: handle },
    heading(),
    notice,
    fields.map((item) => item.element),
    formError,
    submit,
    h(
      "p",
      { class: "auth-switch" },
      h("span", {}, switcher[0]),
      " ",
      h("a", { href: switcher[2] }, switcher[1]),
    ),
  );

  if (mode === "signin" && query.get("reset") === "done") {
    notice.textContent = "Password changed. Sign in with your new password.";
    notice.hidden = false;
  }
  if (mode === "signin" && query.get("registered") === "1") {
    notice.textContent = "Account created. Sign in to continue.";
    notice.hidden = false;
  }
  if (mode === "signin" && query.get("deleted") === "1") {
    notice.textContent = "Your account and all its documents were deleted.";
    notice.hidden = false;
  }
  if (mode === "signin" && query.get("expired") === "1") {
    notice.textContent = "Your session ended. Sign in again to continue.";
    notice.hidden = false;
  }
  if (mode === "signup") {
    // On a public demo, say up front that accounts and their documents are temporary.
    session
      .serviceInfo()
      .then((info) => {
        const hours = (info.demo?.account_lifetime_seconds ?? 0) / 3600;
        if (!hours) return;
        const span = hours === 1 ? "one hour" : `${Number(hours.toFixed(1))} hours`;
        notice.textContent = `This is a demo. Your account and all its documents are deleted ${span} after you create it.`;
        notice.hidden = false;
      })
      .catch(() => {});
  }
  if (mode === "resetConfirm" && !resetToken) {
    showError("This page needs the link from your reset email. Request a new link if it expired.");
    submit.disabled = true;
  }

  main.append(
    h(
      "div",
      { class: "auth" },
      h("h1", { class: "display auth-title" }, "Lost paper document?", h("br"), "Not anymore."),
      h("div", { class: "auth-stage" }, form),
    ),
  );
  return { title: copy.title };
}
