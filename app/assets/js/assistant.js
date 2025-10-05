(function () {

  // ─────────────────────────────────────────────
  // 🌐 Determine Base URL
  // ─────────────────────────────────────────────
  function getScriptBaseUrl() {
    return [...document.getElementsByTagName('script')]
      .map(script => script.src.includes('assistant.js') ? new URL(script.src).origin : null)
      .find(Boolean) || '';
  }

  const baseUrl = getScriptBaseUrl();
  if (!baseUrl) {
    console.error('Base URL not found for assistant.js');
    return;
  }

  // ─────────────────────────────────────────────
  // 🔍 Load Script Tag and Query Params
  // ─────────────────────────────────────────────
  const scriptTag = [...document.getElementsByTagName('script')]
    .find(script => script.src.includes('assistant.js'));

  const urlParams = scriptTag?.src.includes('?')
    ? new URLSearchParams(scriptTag.src.split('?')[1])
    : new URLSearchParams();

  const now = Date.now();
  const botId = urlParams.get('bot_id') || 'a3cbda58fd2b870c12f6734117d65cac';

  // Set global values
  window.BOT_ID = botId;
  window.BASE_URL = baseUrl;

  // ─────────────────────────────────────────────
  // 📦 Inject CSS and JS Resources
  // ─────────────────────────────────────────────
  function insertResources() {
    const head = document.head;

    const cssHref = `${baseUrl}/static/dist/teamai.css?v=${now}`;
    if (!document.querySelector(`link[href="${cssHref}"]`)) {
      const link = document.createElement('link');
      link.rel = 'stylesheet';
      link.href = cssHref;
      link.crossOrigin = 'anonymous';
      head.appendChild(link);
    }

    const jsSrc = `${baseUrl}/static/dist/teamai.js?v=${now}`;
    if (!document.querySelector(`script[src="${jsSrc}"]`)) {
      const script = document.createElement('script');
      script.type = 'module';
      script.crossOrigin = 'anonymous';
      script.src = jsSrc;
      head.appendChild(script);
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', insertResources);
  } else {
    insertResources();
  }

  // ─────────────────────────────────────────────
  // 🧱 Ensure Chat Container Exists
  // ─────────────────────────────────────────────
  document.addEventListener('DOMContentLoaded', () => {
    if (!document.getElementById('teamai')) {
      const container = document.createElement('div');
      container.id = 'teamai';
      document.body.appendChild(container);
    }
  });
})();
