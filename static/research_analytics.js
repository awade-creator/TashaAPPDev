(() => {
  const id = document.currentScript.dataset.measurementId;
  const panel = document.getElementById("bd-analytics-choice");
  let loaded = false;
  function enable() {
    if (loaded) return;
    loaded = true;
    window.dataLayer = window.dataLayer || [];
    window.gtag = function () { window.dataLayer.push(arguments); };
    gtag("js", new Date());
    gtag("config", id, {send_page_view: false, allow_google_signals: false, allow_ad_personalization_signals: false, page_location: location.origin + location.pathname, page_referrer: ""});
    gtag("event", "page_view", {page_location: location.origin + location.pathname, page_referrer: "", page_title: document.title});
    const script = document.createElement("script");
    script.async = true;
    script.src = "https://www.googletagmanager.com/gtag/js?id=" + encodeURIComponent(id);
    document.head.appendChild(script);
  }
  function choice(value) {
    try { localStorage.setItem("bd_analytics_consent", value); } catch (_) {}
    window["ga-disable-" + id] = value !== "allow";
    if (value === "allow") enable();
    panel.hidden = true;
  }
  document.getElementById("bd-ga-yes").onclick = () => choice("allow");
  document.getElementById("bd-ga-no").onclick = () => choice("decline");
  let saved;
  try { saved = localStorage.getItem("bd_analytics_consent"); } catch (_) {}
  if (saved === "allow" || saved === "decline") choice(saved);
})();