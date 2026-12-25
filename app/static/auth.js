const signup = location.pathname === "/signup";
const form = document.querySelector("form");
const password = document.querySelector("#password");
const reveal = document.querySelector("#reveal");
const submit = document.querySelector("#submit");
const error = document.querySelector("#error");
const action = signup ? "Create account" : "Sign in";
document.title = action + " · Talent Market Scout";

function syncSession() {
  try {
    sessionStorage.removeItem("run");
    sessionStorage.removeItem("previousRun");
    localStorage.setItem("scout:session", Date.now().toString());
  } catch {
    // Browser storage can be unavailable even when session cookies work.
  }
}

// The server only serves this page to signed-out visitors.
if (!signup) syncSession();

if (signup) {
  document.querySelector("#heading").textContent = "Create your account";
  document.querySelector("#subtitle").textContent = "Set up your hiring research workspace.";
  document.querySelector("#business").hidden = false;
  document.querySelector("#company").required = true;
  password.autocomplete = "new-password";
  password.placeholder = "Create a password";
  password.minLength = 8;
  password.setAttribute("aria-describedby", "hint");
  document.querySelector("#hint").hidden = false;
  document.querySelector(".switch span").textContent = "Already have an account?";
  const link = document.querySelector(".switch a");
  link.href = "/login";
  link.textContent = "Sign in";
  form.action = "/auth/signup";
}
submit.firstElementChild.textContent = action;
form.hidden = false;

reveal.onclick = () => {
  const show = password.type === "password";
  password.type = show ? "text" : "password";
  reveal.setAttribute("aria-label", show ? "Hide password" : "Show password");
};
form.onsubmit = async (event) => {
  event.preventDefault();
  if (submit.disabled) return;
  error.textContent = "";
  submit.disabled = true;
  submit.firstElementChild.textContent = signup ? "Creating account…" : "Signing in…";
  const data = Object.fromEntries(new FormData(form));
  if (!signup) delete data.company;
  try {
    const response = await fetch(form.action, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data),
    });
    const result = await response.json();
    if (response.ok && result.ok) {
      syncSession();
      location.replace("/");
      return;
    }
    error.textContent = result.detail || "Please check your details and try again.";
  } catch {
    error.textContent = "Unable to reach the server. Please try again.";
  }
  submit.disabled = false;
  submit.firstElementChild.textContent = action;
};
