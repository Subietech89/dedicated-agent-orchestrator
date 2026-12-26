document.getElementById("ping")?.addEventListener("click", () => {
  const out = document.getElementById("out");
  if (out) out.textContent = "{{project_name}} is live!";
});
