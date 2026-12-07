/* GitHub Pages only. The original renderer calls this in-page, no-data transport. */
(() => {
  "use strict";

  const onboardingRoute = "/v1/profile/onboarding";
  const demoProfile = { onboarding_complete: true, consents: {} };
  let onboardingComplete = false;

  const read = new Map([
    ["/v1/status", () => ({ status: "degraded" })],
    ["/v1/cards", () => ({ cards: [] })],
    ["/v1/profile", () => ({ profile: onboardingComplete ? demoProfile : null })],
    ["/v1/sources", () => ({ status: "unavailable", sources: [] })],
    ["/capabilities", () => ({
      capabilities: { onboarding: { status: "available", method: "POST", path: onboardingRoute } },
      routes: []
    })],
    ["/v1/discovery-targets", () => ({
      status: "unavailable",
      message: "The discovery dataset is omitted from this static demo."
    })]
  ]);

  function json(body, status = 200) {
    return new Response(JSON.stringify(body), {
      status, headers: { "Content-Type": "application/json" }
    });
  }

  function unavailable() {
    return json({ error: {
      code: "static_demo_unavailable",
      message: "This local-service operation is unavailable in the static demo."
    } }, 503);
  }

  window.fetch = async (input, options) => {
    if (typeof input !== "string" || !input.startsWith("/") || input.startsWith("//")) return unavailable();
    const url = new URL(input, location.origin);
    if (url.origin !== location.origin) return unavailable();
    const method = String(options?.method ?? "GET").toUpperCase();

    if (method === "GET" && read.has(url.pathname)) return json(read.get(url.pathname)());
    if (method === "POST" && url.pathname === "/session/bootstrap") {
      // A fixed UI-contract marker with no credential or session authority.
      return json({ auth_method: "same_origin_session", csrf_token: "pages-no-data" });
    }
    if (method === "POST" && url.pathname === onboardingRoute) {
      // Only remember the navigation transition. Do not read or retain choices.
      onboardingComplete = true;
      return json({ profile: demoProfile });
    }
    return unavailable();
  };
})();
