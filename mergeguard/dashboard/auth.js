const authForm = document.querySelector("#auth-form");
if (authForm) {
  authForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const error = document.querySelector("#auth-error");
    const button = authForm.querySelector("button[type=submit]");
    error.hidden = true;
    button.disabled = true;
    const payload = Object.fromEntries(new FormData(authForm));
    try {
      const response = await fetch(authForm.dataset.endpoint, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const result = await response.json();
      if (!response.ok) throw new Error(typeof result.detail === "string" ? result.detail : "Please check your details and try again.");
      window.location.assign("/");
    } catch (problem) {
      error.textContent = problem.message || "Could not connect to the account service.";
      error.hidden = false;
    } finally {
      button.disabled = false;
    }
  });
}

document.querySelectorAll("[data-logout]").forEach((button) => {
  button.addEventListener("click", async () => {
    button.disabled = true;
    try { await fetch("/auth/logout", { method: "POST" }); }
    finally { window.location.assign("/login"); }
  });
});

const userName = document.querySelector("[data-user-name]");
if (userName) {
  fetch("/auth/me").then((response) => response.ok ? response.json() : null)
    .then((data) => { if (data?.user) userName.textContent = data.user.name; })
    .catch(() => {});
}
