// Auth screens: log in, sign up (email verification), forgot / reset password.
// Emailed links land on /verify?token=... or /reset?token=...; the page POSTs the
// token only when the user clicks, so link scanners can't use it up.
import { ApiError } from "./store.js";

const MIN_PASSWORD = 8;

export function createAuthView({ store, els, onAuthed }) {
  let token = null;
  let sent = { kind: "verify", email: "" };
  const forms = { login: els.loginForm, signup: els.signupForm, forgot: els.forgotForm, reset: els.resetForm };

  function clearMessages() {
    els.error.textContent = "";
    els.info.textContent = "";
    els.unverifiedResend.hidden = true;
  }

  function show(mode) {
    els.view.dataset.mode = mode;
    els.view.querySelectorAll("[data-show]").forEach((node) => {
      node.hidden = !node.dataset.show.split(" ").includes(mode);
    });
    els.view.querySelectorAll(".auth-tab").forEach((t) => {
      const on = t.dataset.go === mode;
      t.classList.toggle("active", on);
      t.setAttribute("aria-selected", String(on));
    });
    clearMessages();
    els.view.querySelector(`[data-show~="${mode}"] input`)?.focus();
  }

  function showSent(kind, email) {
    sent = { kind, email };
    els.sentText.textContent = kind === "verify"
      ? `We sent a confirmation link to ${email}. Open it to finish creating your account.`
      : `If an account exists for ${email}, we sent a password reset link. It expires in 1 hour.`;
    show("sent");
  }

  // Runs an async action with the button disabled and errors shown inline.
  async function run(button, action) {
    clearMessages();
    button.disabled = true;
    try {
      await action();
    } catch (err) {
      els.error.textContent = err instanceof ApiError ? err.message : "Something went wrong. Try again.";
      els.unverifiedResend.hidden = err?.code !== "unverified";
      if (!(err instanceof ApiError)) console.error(err);
    } finally {
      button.disabled = false;
    }
  }

  const submitter = (form) => form.querySelector('[type="submit"]');
  const passwordsMatch = (form) => {
    if (form.password.value.length < MIN_PASSWORD) {
      els.error.textContent = `Password must be at least ${MIN_PASSWORD} characters.`;
      return false;
    }
    if (form.password.value !== form.confirm.value) {
      els.error.textContent = "Passwords don't match.";
      form.confirm.focus();
      return false;
    }
    return true;
  };
  const finish = (user) => {
    Object.values(forms).forEach((f) => f.reset());
    if (location.pathname === "/verify" || location.pathname === "/reset") history.replaceState(null, "", "/");
    onAuthed(user);
  };

  forms.login.addEventListener("submit", (e) => {
    e.preventDefault();
    const f = forms.login;
    run(submitter(f), async () => finish(await store.auth.login({ email: f.email.value, password: f.password.value })));
  });

  forms.signup.addEventListener("submit", (e) => {
    e.preventDefault();
    const f = forms.signup;
    clearMessages();
    if (!passwordsMatch(f)) return;
    run(submitter(f), async () => {
      await store.auth.signup({ email: f.email.value, displayName: f.displayName.value, password: f.password.value });
      showSent("verify", f.email.value.trim());
      f.reset();
    });
  });

  forms.forgot.addEventListener("submit", (e) => {
    e.preventDefault();
    const f = forms.forgot;
    run(submitter(f), async () => {
      await store.auth.forgotPassword(f.email.value);
      showSent("reset", f.email.value.trim());
    });
  });

  forms.reset.addEventListener("submit", (e) => {
    e.preventDefault();
    const f = forms.reset;
    clearMessages();
    if (!passwordsMatch(f)) return;
    run(submitter(f), async () => finish(await store.auth.resetPassword(token, f.password.value)));
  });

  els.verifyBtn.addEventListener("click", () =>
    run(els.verifyBtn, async () => finish(await store.auth.verifyEmail(token))));

  els.resendBtn.addEventListener("click", () => run(els.resendBtn, async () => {
    if (sent.kind === "verify") await store.auth.resendVerification(sent.email);
    else await store.auth.forgotPassword(sent.email);
    els.info.textContent = "Sent again. It can take a minute to arrive.";
  }));

  els.unverifiedResend.addEventListener("click", () => run(els.unverifiedResend, async () => {
    const email = forms.login.email.value.trim();
    await store.auth.resendVerification(email);
    showSent("verify", email);
  }));

  els.view.addEventListener("click", (e) => {
    const go = e.target.closest("[data-go]")?.dataset.go;
    if (!go) return;
    if (location.pathname === "/verify" || location.pathname === "/reset") history.replaceState(null, "", "/");
    show(go);
  });

  return {
    /** @param {{mode?: string, token?: string|null, error?: string}} [opts] */
    show({ mode = "login", token: linkToken = null, error = "" } = {}) {
      token = linkToken;
      els.view.hidden = false;
      if ((mode === "verify" || mode === "reset") && !token) {
        show("login");
        els.error.textContent = "That link is incomplete. Request a new one.";
        return;
      }
      show(mode);
      if (error) els.error.textContent = error;
    },
    hide() { els.view.hidden = true; },
  };
}
