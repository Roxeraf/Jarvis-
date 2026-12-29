// Runs before the page is painted, so that the chosen look does not flash. "auto" follows the device.
(() => {
  const saved = localStorage.getItem("jarvis.theme");
  if (saved === "light" || saved === "dark") document.documentElement.dataset.theme = saved;
})();
