// Must stay a classic script loaded in <head> before the app module: the CSP forbids inline scripts.
try {
  const theme = localStorage.getItem("xlr8flo.theme");
  if (theme === "light" || theme === "dark") {
    document.documentElement.setAttribute("data-theme", theme);
  }
} catch {
  // System preference remains the safe pre-paint fallback when storage is unavailable.
}
