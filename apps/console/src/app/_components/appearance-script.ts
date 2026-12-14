// Responsibility: The inline script that wears the saved Settings - Dark or Light, the viewport's backdrop - on <html>
// before the first paint, so a light console never flashes dark.
// Boundaries: pure text, the same line ui/index.html carries; ui/js/shell/appearance.js owns the menu and the two keys.

export const APPEARANCE_SCRIPT =
  'try{var d=document.documentElement,s=localStorage;d.dataset.theme=s.getItem("hexera.theme")==="light"?"light":"dark";d.dataset.viewport=s.getItem("hexera.viewport")==="neutral"?"neutral":"charcoal"}catch(e){}';
