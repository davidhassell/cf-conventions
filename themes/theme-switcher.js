(function () {
  const lsKey = 'theme-mode';
  const darkStyle = document.getElementById('theme-dark');
  const lightStyle = document.getElementById('theme-light');

  function applyMode(mode) {
    darkStyle.media = mode === 'dark' ? 'all' : 'not all';
    lightStyle.media = mode === 'light' ? 'all' : 'not all';
  }

  let mode;

  try {
    mode = localStorage.getItem(lsKey);
  } catch (error) {
    // Storage may be unavailable for local HTML files.
  }

  if (mode !== 'light' && mode !== 'dark') {
    mode = window.matchMedia('(prefers-color-scheme: dark)').matches
      ? 'dark' : 'light';
  }

  applyMode(mode);

  window.toggleTheme = function () {
    mode = mode === 'dark' ? 'light' : 'dark';
    applyMode(mode);

    try {
      localStorage.setItem(lsKey, mode);
    } catch (error) {
      // Theme switching remains available without storage.
    }
  };
})();
